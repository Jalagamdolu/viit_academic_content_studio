"""Module 2 eval: question paper drafting against the SYNTHETIC blueprint and question bank.

    RUN_LIVE_GEMINI=1 uv run python evals/run_question_paper_eval.py [--langsmith]
    uv run python evals/run_question_paper_eval.py --fake

Same steps as the sealed workflow (its own helpers): Python plans the slots
(viit_rules.blueprint.plan_slots) -> question_paper_slots/v1 writes question text only ->
question_tag/v1 tags blind -> review() decides -> only failing slots are asked again (max 2).
SYNTHETIC course and bank only - never a real paper. METRICS ONLY: no question text is
printed or uploaded (failing check codes go to stderr).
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
from viit_llm.prompts import QUESTION_PAPER_SLOTS_V2, QUESTION_TAG_V1
from viit_llm.transport import TransportResult, Usage
from viit_rules.blueprint import BlueprintSpec, plan_slots
from viit_schemas.llm.question_paper_slots import QuestionPaperSlotsV2
from viit_schemas.llm.question_tag import QuestionTagV1
from viit_worker.workflows.question_paper import (
    MAX_REPAIR_ROUNDS,
    apply_slot_texts,
    apply_tags,
    review,
    slot_prompt_inputs,
)

ROOT = Path(__file__).resolve().parents[1]
COURSE = json.loads(
    (ROOT / "evals/datasets/syllabus_extraction/syn_ds/labels.json").read_text(encoding="utf-8")
)
VERB = {"L1": "Define", "L2": "Explain", "L3": "Apply", "L4": "Compare"}
LEVEL = {v: k for k, v in VERB.items()}


def blueprints() -> list[tuple[str, BlueprintSpec]]:
    with (ROOT / "supabase/seed/exam.blueprints.csv").open(encoding="utf-8") as f:
        return [
            (r["name"][:14], BlueprintSpec.model_validate_json(r["spec"]))
            for r in csv.DictReader(f)
        ]


def bank() -> list[dict[str, Any]]:
    with (ROOT / "supabase/seed/exam.question_bank.csv").open(encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r["course_code"] == COURSE["course_code"]]


class FakePaper:
    """Writes each slot with a verb for its level; the tagger reads the verb."""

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
            lines = re.findall(r"^\[(\d+)\] (\w+)", prompt, re.M)
            tags = [{"index": int(i), "bloom_level": LEVEL[v], "co_code": "CO1"} for i, v in lines]
            return TransportResult(text=json.dumps({"tags": tags}), usage=Usage(300, 60, 0))
        slots = re.findall(r"^\[([A-Z]\d+)\] .*Bloom's (L\d)", prompt, re.M)
        qs = [{"slot_id": s, "text": f"{VERB[lv]} synthetic item {s}."} for s, lv in slots]
        return TransportResult(text=json.dumps({"questions": qs}), usage=Usage(900, 200, 0))


def context(spec: BlueprintSpec) -> dict[str, Any]:
    units = [
        {
            "number": u["number"],
            "title": u["title"],
            "topics": "; ".join(t["title"] for t in u["topics"]),
        }
        for u in COURSE["units"]
    ]
    cos = COURSE["course_outcomes"]
    slots = plan_slots(spec, [c["code"] for c in cos], [u["number"] for u in units])
    return {
        "course_title": f"{COURSE['course_code']} {COURSE['course_title']}",
        "spec": spec.model_dump(mode="json"),
        "units": units,
        "course_outcomes": cos,
        "bank": [{**b, "unit_number": int(b["unit_number"])} for b in bank()],
        "slots": [vars(s) for s in slots],
    }


async def one(client: Any, settings: Settings, spec: BlueprintSpec) -> Metrics:
    workflow = uuid4()
    ctx = context(spec)
    questions: dict[str, dict[str, Any]] = {}
    redo = [s["id"] for s in ctx["slots"]]
    notes: list[str] = []
    first, rounds, asked = False, 0, 0
    for attempt in range(1, MAX_REPAIR_ROUNDS + 2):
        todo = [s for s in ctx["slots"] if s["id"] in redo]
        asked += len(todo)
        task = settings.llm_task("question_paper")
        drafted = await client.generate(
            QUESTION_PAPER_SLOTS_V2, slot_prompt_inputs(ctx, todo, notes), QuestionPaperSlotsV2,
            model=task.model, chain=task.chain, thinking_level=task.thinking_level,
            workflow_id=workflow, node="eval_slots", item_key="slots", attempt=attempt, sealed=True,
        )  # fmt: skip
        questions = apply_slot_texts(ctx, questions, todo, drafted.value)
        tag_task = settings.llm_task("question_tag")
        tagged = await client.generate(
            QUESTION_TAG_V1,
            {
                "course_outcomes": "\n".join(f"{c['code']}: {c['statement']}" for c in ctx["course_outcomes"]),
                "questions": "\n".join(f"[{i}] {q['text']}" for i, q in enumerate(questions.values())),
            },
            QuestionTagV1,
            model=tag_task.model, chain=tag_task.chain, thinking_level=tag_task.thinking_level,
            workflow_id=workflow, node="eval_tag", item_key="all", attempt=attempt, sealed=True,
        )  # fmt: skip
        questions = apply_tags(ctx, questions, tagged.value)
        report, redo, notes = review(ctx, questions)
        if attempt == 1:
            first = report.passed and not redo
        if not redo or attempt > MAX_REPAIR_ROUNDS:
            break
        rounds += 1
    agree = sum(q.get("tagged_bloom") == q["bloom_level"] for q in questions.values()) / max(
        len(questions), 1
    )
    codes = sorted(i.code for i in report.errors)
    if codes or redo:  # check codes / slot ids only (never question text)
        print(
            "remaining:",
            ", ".join(codes) or "-",
            "| level mismatch slots:",
            len(redo),
            file=sys.stderr,
        )
    return {
        "first_try": first,
        "rounds": rounds,
        "passed": report.passed,
        "bloom_agree": round(agree, 2),
        "slots_asked": asked,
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
        client, store = new_client(transport, shared=not args.fake)
        rows.append((name, {**await one(client, settings, spec), **usage(store)}))
    print_table(
        f"Question paper eval - {QUESTION_PAPER_SLOTS_V2.name}/{QUESTION_PAPER_SLOTS_V2.version} "
        f"+ {QUESTION_TAG_V1.name}/{QUESTION_TAG_V1.version} (metrics only)",
        rows,
    )
    if args.langsmith and not args.fake:
        upload(
            "viit-question-paper-synthetic",
            f"{QUESTION_PAPER_SLOTS_V2.name}/{QUESTION_PAPER_SLOTS_V2.version}",
            rows,
        )
    return 0 if all(m["passed"] for _, m in rows) or not args.fake else 1


if __name__ == "__main__":
    run(main, parser(__doc__).parse_args())
