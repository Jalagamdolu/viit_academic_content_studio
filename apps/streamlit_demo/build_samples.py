"""Developer tool: run every demo step once on Gemini (synthetic TST101 data) and store the
model answers in samples/cached.json, so "Show sample result" works without quota.

    apps/streamlit_demo/.venv/Scripts/python apps/streamlit_demo/build_samples.py

Reads GEMINI_API_KEY (and optional GEMINI_MODEL) from the environment or the repo's .env.
Never run it on real VIIT documents.
"""

from __future__ import annotations

import json
import os
import sys
import time

import demo_core as c
from viit_schemas.lesson_plan import CoPoCell

DEFAULT_MODEL = "gemini-3.5-flash-lite"


def env(name: str) -> str:
    if os.environ.get(name):
        return os.environ[name]
    path = c.HERE.parents[1] / ".env"
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        key, _, value = line.partition("=")
        if key.strip() == name:
            return value.strip().strip('"')
    return ""


def main() -> int:
    calls: list[c.CallRecord] = []
    out = c.SAMPLES / "cached.json"
    ask = c.RecordingAsk(
        c.GeminiAsk(env("GEMINI_API_KEY"), env("GEMINI_MODEL") or DEFAULT_MODEL, calls.append),
        c.load_cached(),  # resumable: steps already stored are not asked again
    )
    try:
        steps(ask)
    finally:
        out.write_text(json.dumps(ask.store, indent=1, ensure_ascii=False), encoding="utf-8")
        print("AI calls:", len(calls), "ok:", sum(r.ok for r in calls), "->", out.name)
    return 0


def steps(ask: c.RecordingAsk) -> None:
    seed = c.load_seed()
    pdf = c.SYLLABUS_PDF.read_bytes()
    content = c.extract_syllabus(ask, pdf)
    print("syllabus errors:", len(c.syllabus_report(content, pdf, seed["course_code"]).errors))

    cells: list[CoPoCell] = c.suggest_co_po(ask, content, seed["outcomes"])
    print(
        "co-po cells:",
        len(cells),
        "passed:",
        c.co_po_check(cells, content, seed["outcomes"])[1].passed,
    )

    alloc = c.allocate_plan(content, seed)
    drafts: dict[str, dict[str, object]] = {}
    for i in range(len(content.units)):
        drafts |= c.draft_unit(ask, content, alloc, i, seed["methods"])
    print("plan passed:", c.plan_report(alloc, content, drafts, seed["methods"]).passed)

    ctx = c.paper_context(content, seed)
    questions = c.draft_paper(ask, ctx, {})
    report, redo, _ = c.review_paper(ctx, questions)
    print("paper passed:", report.passed, "redo:", len(redo))  # counts only, never text

    chunks = c.notes_chunks(c.NOTES_PDF.read_bytes())
    topic = content.units[0].topics[0].title
    sources = c.retrieve(chunks, topic + " " + content.units[0].title, "TST101 lecture notes")
    material = c.draft_lecture(ask, content, 0, topic, sources)
    report = c.lecture_report(material, sources)
    if not report.passed:  # one repair round with the validator's exact reasons
        print("lecture issues:", [i.code for i in report.errors])
        notes = [i.message for i in report.errors]
        material = c.draft_lecture(ask, content, 0, topic, sources, notes, attempt=1)
        report = c.lecture_report(material, sources)
    print("lecture passed:", report.passed, [i.code for i in report.errors])

    candidates = ask.store.setdefault("candidates", {})
    for i, unit in enumerate(c.unit_refs(content)):
        if f"unit-{i}" not in candidates:
            time.sleep(6)  # stay under Wikimedia's unidentified search rate
            candidates[f"unit-{i}"] = c.gather_candidates(unit)
        picked = c.rank_unit(ask, content, i, candidates[f"unit-{i}"])
        print(f"unit {i + 1}: {len(candidates[f'unit-{i}'])} candidates, {len(picked)} picked")
    ask.store["meta"] = {"model": ask.inner.model if isinstance(ask.inner, c.GeminiAsk) else ""}


if __name__ == "__main__":
    sys.exit(main())
