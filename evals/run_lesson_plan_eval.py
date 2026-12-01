"""Lesson plan drafting eval on the SYNTHETIC syllabi (same prompt and rules as the graph).

    RUN_LIVE_GEMINI=1 uv run python evals/run_lesson_plan_eval.py [--langsmith]  # real Gemini
    uv run python evals/run_lesson_plan_eval.py --fake                  # self-check, no key

For each synthetic syllabus: allocate sessions on a synthetic term (4 theory slots a week,
4 Jan - 24 Apr 2027, one exam week, Sundays + 4 holidays off), draft every unit with
lesson_plan_unit/v1, validate with viit_rules.lesson_plan, repair failing units (max 2
rounds). Reports: % of sessions passing validation on the first try, repair rounds used,
final result, calls, tokens and cost per plan. Synthetic data only (evals/README.md).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from viit_core.config import Settings
from viit_llm.llm import LlmClient
from viit_llm.prompts import LESSON_PLAN_UNIT_V1
from viit_llm.store import InMemoryCallStore
from viit_llm.transport import GoogleGenAITransport, TransportResult, Usage
from viit_rules.allocation import allocate
from viit_rules.lesson_plan import failing_units, validate_lesson_plan
from viit_schemas.lesson_plan import (
    Allocation,
    CalendarDay,
    PlanSession,
    TimetableSlot,
    TopicRef,
    UnitRef,
)
from viit_schemas.llm.lesson_plan_unit import LessonPlanUnitV1
from viit_schemas.syllabus import ValidationReport

DATASET = Path(__file__).resolve().parent / "datasets" / "syllabus_extraction"
START, LAST = date(2027, 1, 4), date(2027, 4, 24)
HOLIDAYS = {date(2027, 1, 14), date(2027, 1, 26), date(2027, 3, 22), date(2027, 4, 14)}
EXAMS = {date(2027, 2, 22) + timedelta(days=i) for i in range(6)}
TIMETABLE = [
    TimetableSlot(weekday=d, start_period=p, kind="theory")
    for d, p in ((1, 2), (2, 3), (3, 1), (5, 4))
]
MAX_REPAIR_ROUNDS = 2


def calendar() -> list[CalendarDay]:
    days = []
    d = START
    while d <= LAST:
        off = d.isoweekday() == 7 or d in HOLIDAYS
        kind: Literal["working", "holiday", "exam"] = (
            "holiday" if off else "exam" if d in EXAMS else "working"
        )
        days.append(CalendarDay(date=d, day_type=kind, periods=0 if kind != "working" else 7))
        d += timedelta(days=1)
    return days


def units_from(labels: dict[str, Any]) -> list[UnitRef]:
    out = []
    for ui, u in enumerate(labels["units"]):
        n = len(u["topics"])
        topics = []
        for ti, t in enumerate(u["topics"]):
            # hours missing per topic (syn_dbms): split the unit's hours, as faculty would
            hours = t["hours"] if t["hours"] is not None else round((u["hours"] or n) / n, 1)
            topics.append(TopicRef(id=f"u{ui}t{ti}", title=t["title"], hours=hours))
        out.append(UnitRef(id=f"u{ui}", number=u["number"], title=u["title"], topics=topics))
    return out


class FakeTransport:
    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        files: Any,
        response_schema: Any,
        thinking_level: str | None = None,
    ) -> TransportResult:
        nos = [int(n) for n in re.findall(r"^Session (\d+) \|", prompt, re.M)]
        cos = re.findall(r"^(CO\d+):", prompt, re.M)
        books = re.findall(
            r"^- (.+)$",
            prompt.split("Books from the syllabus")[1].split("Teaching methods")[0],
            re.M,
        )
        unit = int(re.search(r"^Unit: Unit (\d+):", prompt, re.M).group(1))  # type: ignore[union-attr]
        co = [cos[(unit - 1) % len(cos)]] if cos else []
        body = {
            "sessions": [
                {
                    "session_no": n,
                    "objective": "Explain the topic.",
                    "method": "Lecture",
                    "activity": "Board work.",
                    "co_codes": co,
                    "references": books[:1],
                }
                for n in nos
            ]
        }
        return TransportResult(text=json.dumps(body), usage=Usage(1500, 600, 0))


async def plan_one(
    client: LlmClient, settings: Settings, name: str, labels: dict[str, Any]
) -> dict[str, Any]:
    units = units_from(labels)
    alloc: Allocation = allocate(units, calendar(), TIMETABLE, start=START, last_instruction=LAST)
    cos = labels["course_outcomes"]
    books = [*labels["textbooks"], *labels["references"]]
    methods = list(settings.lesson_methods)
    task = settings.llm_task("lesson_plan")
    workflow = uuid4()
    drafts: dict[int, dict[str, Any]] = {}

    async def draft(ui: int, attempt: int, notes: list[str]) -> None:
        unit = units[ui]
        titles = {t.id: t.title for t in unit.topics}
        lines = [
            f"Session {s.session_no} | {s.date} | "
            + (
                "Buffer/revision for this unit"
                if s.is_buffer
                else "Topic: " + "; ".join(titles[t] for t in s.topic_ids)
            )
            for s in alloc.sessions
            if s.unit_index == ui
        ]
        repair = (
            (
                "\nYour previous draft for this unit had these problems. Fix all of them and keep "
                "everything else:\n" + "\n".join(f"- {n}" for n in notes)
            )
            if notes
            else ""
        )
        result = await client.generate(
            LESSON_PLAN_UNIT_V1,
            {
                "course_title": f"{labels['course_code']} {labels['course_title']}",
                "unit": f"Unit {unit.number}: {unit.title}",
                "sessions": "\n".join(lines),
                "course_outcomes": "\n".join(f"{c['code']}: {c['statement']}" for c in cos),
                "books": "\n".join(f"- {b}" for b in books) or "(none)",
                "methods": ", ".join(methods),
                "repair_notes": repair,
            },
            LessonPlanUnitV1,
            model=task.model,
            chain=task.chain,
            thinking_level=task.thinking_level,
            workflow_id=workflow,
            node="eval_unit",
            item_key=f"unit-{ui}",
            attempt=attempt,
        )
        allowed = {s.session_no for s in alloc.sessions if s.unit_index == ui}
        for d in result.value.sessions:
            if d.session_no in allowed:
                drafts[d.session_no] = d.model_dump()

    def sessions() -> list[PlanSession]:
        return [
            PlanSession(
                **a.model_dump(),
                objective=drafts.get(a.session_no, {}).get("objective"),
                method=drafts.get(a.session_no, {}).get("method"),
                activity=drafts.get(a.session_no, {}).get("activity"),
                co_codes=drafts.get(a.session_no, {}).get("co_codes") or [],
                references=drafts.get(a.session_no, {}).get("references") or [],
            )
            for a in alloc.sessions
        ]

    def check() -> ValidationReport:
        return validate_lesson_plan(
            alloc,
            sessions(),
            units,
            co_codes=[c["code"] for c in cos],
            textbooks=books,
            methods=methods,
        )

    await asyncio.gather(*(draft(ui, 1, []) for ui in range(len(units))))
    report = check()
    bad_sessions = {i.path for i in report.errors if i.path.startswith("sessions[")}
    first_try = 1 - len(bad_sessions) / max(len(alloc.sessions), 1)
    rounds = 0
    while not report.passed and rounds < MAX_REPAIR_ROUNDS:
        rounds += 1
        failing = failing_units(report) or list(range(len(units)))
        plan_level = [i.message for i in report.errors if i.unit is None]
        await asyncio.gather(
            *(
                draft(
                    ui, rounds + 1, [i.message for i in report.errors if i.unit == ui] + plan_level
                )
                for ui in failing
            )
        )
        report = check()
    return {
        "name": name,
        "sessions": len(alloc.sessions),
        "buffers": alloc.summary.buffer_sessions,
        "first_try": first_try,
        "rounds": rounds,
        "passed": report.passed,
        "errors": len(report.errors),
    }


async def main_async(args: argparse.Namespace) -> int:
    settings = Settings()
    if args.fake:
        transport: Any = FakeTransport()
        settings = Settings(
            gemini_model_lesson_plan="fake-model", gemini_model_lesson_plan_fallback=""
        )
    else:
        if os.environ.get("RUN_LIVE_GEMINI") != "1" or not os.environ.get("GEMINI_API_KEY"):
            print("Set RUN_LIVE_GEMINI=1 and GEMINI_API_KEY (or use --fake).", file=sys.stderr)
            return 2
        transport = GoogleGenAITransport(os.environ["GEMINI_API_KEY"])
        if args.thinking is not None:
            settings = Settings(gemini_thinking_lesson_plan=args.thinking)
    task = settings.llm_task("lesson_plan")
    print(
        f"\nLesson plan eval - prompt {LESSON_PLAN_UNIT_V1.name}/{LESSON_PLAN_UNIT_V1.version}, "
        f"chain {' > '.join(task.chain)}, thinking {task.thinking_level or 'default'}\n"
    )
    print(
        f"{'case':<12} {'sessions':>8} {'buffers':>8} {'1st-try ok':>11} {'rounds':>7} {'final':>7} "
        f"{'calls':>6} {'tokens':>8} {'cost':>8}"
    )
    rows: list[tuple[str, dict[str, Any]]] = []
    for case in sorted(p for p in DATASET.iterdir() if (p / "labels.json").is_file()):
        store = InMemoryCallStore()
        client = LlmClient(transport=transport, store=store, run_token_budget=10_000_000)
        r = await plan_one(
            client,
            settings,
            case.name,
            json.loads((case / "labels.json").read_text(encoding="utf-8")),
        )
        tokens = sum(c.input_tokens + c.output_tokens + c.thinking_tokens for c in store.rows)
        cost = sum(c.cost_usd for c in store.rows)
        print(
            f"{r['name']:<12} {r['sessions']:>8} {r['buffers']:>8} {r['first_try']:>10.0%} {r['rounds']:>7} "
            f"{'pass' if r['passed'] else 'FAIL':>7} {len(store.rows):>6} {tokens:>8} ${cost:>7.4f}"
        )
        rows.append((r["name"], {k: r[k] for k in ("first_try", "rounds", "passed", "errors")}))
    if args.langsmith and not args.fake:
        from common import upload

        upload(
            "viit-lesson-plan-synthetic",
            f"{LESSON_PLAN_UNIT_V1.name}/{LESSON_PLAN_UNIT_V1.version}",
            rows,
        )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--fake", action="store_true")
    parser.add_argument("--langsmith", action="store_true", help="upload metrics to LangSmith")
    parser.add_argument("--thinking", default=None, help="override the lesson plan thinking level")
    args = parser.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    raise SystemExit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
