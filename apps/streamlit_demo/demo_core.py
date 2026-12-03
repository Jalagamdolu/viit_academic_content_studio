"""Streamlit demo core: the real rules, prompts and schemas, with in-memory state.

No Streamlit imports here, so it is tested with plain pytest. Mirrors the worker's pure
steps (apps/worker/src/viit_worker/workflows/*) without Postgres, LangGraph or Gotenberg.
Synthetic data only. Question paper text never goes to logs or the audit trail.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import threading
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, TypeVar
from urllib.parse import quote

import demo_paths  # noqa: F401  (adds the repo packages to sys.path)
import httpx
from docx import Document
from pydantic import BaseModel
from pypdf import PdfReader
from viit_llm.prompts import (
    CO_PO_SUGGESTION_V1,
    LECTURE_MATERIAL_V1,
    LESSON_PLAN_UNIT_V1,
    QUESTION_PAPER_SLOTS_V2,
    QUESTION_TAG_V1,
    RESOURCE_RANK_V1,
    SYLLABUS_EXTRACTION_V1,
    PromptRef,
)
from viit_rules.allocation import allocate
from viit_rules.blueprint import BLOOM, BlueprintSpec, PaperQuestion, check_paper, plan_slots
from viit_rules.co_po import compute_averages, validate_matrix
from viit_rules.lesson_plan import validate_lesson_plan
from viit_rules.materials import (
    MAX_QUIZ,
    MAX_SECTIONS,
    MIN_QUIZ,
    MIN_SECTIONS,
    check_material,
    chunk_text,
)
from viit_rules.resources import (
    ListItem,
    ResourceRules,
    check_list,
    dedupe_key,
    filter_candidates,
)
from viit_rules.syllabus import validate_syllabus
from viit_schemas.lesson_plan import (
    Allocation,
    CalendarDay,
    CoPoCell,
    PlanSession,
    TimetableSlot,
    TopicRef,
    UnitRef,
)
from viit_schemas.llm.co_po_suggestion import CoPoSuggestionV1
from viit_schemas.llm.lecture_material import LectureMaterialV1
from viit_schemas.llm.lesson_plan_unit import LessonPlanUnitV1
from viit_schemas.llm.question_paper_slots import QuestionPaperSlotsV2
from viit_schemas.llm.question_tag import QuestionTagV1
from viit_schemas.llm.resource_rank import ResourceRankV1
from viit_schemas.llm.syllabus_extraction import SyllabusExtractionV1
from viit_schemas.resources import TEXT_TYPES, Candidate, LinkStatus, ResourceType, Source
from viit_schemas.syllabus import SyllabusContent, ValidationReport
from viit_worker.resources.linkcheck import LinkChecker, LinkCheckRun, user_agent

HERE = Path(__file__).resolve().parent
SAMPLES = HERE / "samples"
SYLLABUS_PDF = SAMPLES / "TST101_syllabus.pdf"
NOTES_PDF = SAMPLES / "TST101_lecture_notes.pdf"

SESSION_AI_LIMIT = 10
DAILY_AI_LIMIT = 100
MAX_UPLOAD_BYTES = 2 * 1024 * 1024

ROLES = ("Faculty", "HoD", "IQAC")
USERS = {"Faculty": "faculty_demo", "HoD": "hod_demo", "IQAC": "iqac_demo"}
ITEMS = {
    "syllabus": "Syllabus",
    "co_po": "CO–PO matrix",  # noqa: RUF001 (typographic dash on purpose)
    "lesson_plan": "Lesson plan",
    "question_paper": "Question paper",
    "lecture": "Lecture material",
    "resources": "Resource list",
}
CONFIRM_ONLY = {"syllabus", "co_po"}  # faculty confirm and lock; the rest need the HoD
IQAC_ITEMS = {"syllabus", "co_po", "lesson_plan", "resources"}  # docs/access-matrix.md
SEALED = {"question_paper"}  # Faculty + HoD only, watermarked downloads

LEVEL_NAMES = {
    "L1": "remember", "L2": "understand", "L3": "apply",
    "L4": "analyse", "L5": "evaluate", "L6": "create",
}  # fmt: skip
BANK_EXAMPLES = 12
EXCERPT_MAX = 1500
TOP_K = 6
MIN_SCORE = 0.4
TARGET_PER_UNIT = 5
_MARKERS = re.compile(r"<{2,}|>{2,}")
_TAGS = re.compile(r"<[^>]+>")
_WORD = re.compile(r"[a-z0-9]{3,}")
_STOP = frozenset(
    [
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "are",
        "was",
        "were",
        "into",
        "its",
        "using",
        "use",
        "their",
        "there",
        "which",
        "what",
        "when",
        "where",
        "how",
        "why",
        "can",
        "will",
        "each",
        "also",
        "than",
        "then",
        "them",
        "they",
        "you",
        "your",
        "our",
        "not",
        "but",
        "all",
        "any",
        "unit",
        "topic",
    ]
)


class DemoError(Exception):
    """A friendly message for the user (no stack traces in the demo UI)."""


# ---------------------------------------------------------------- seed data
def load_seed() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((SAMPLES / "seed.json").read_text(encoding="utf-8"))
    return data


def load_cached() -> dict[str, Any]:
    path = SAMPLES / "cached.json"
    if not path.exists():
        return {}
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def calendar_days(cal: dict[str, Any]) -> list[CalendarDay]:
    start, end = date.fromisoformat(cal["start"]), date.fromisoformat(cal["end"])
    holidays = {date.fromisoformat(d) for d in cal["holidays"]}
    exams = [(date.fromisoformat(a), date.fromisoformat(b)) for a, b in cal["exams"]]
    out = []
    d = start
    while d <= end:
        if d.isoweekday() == 7 or d in holidays:
            kind, periods = "holiday", 0
        elif any(a <= d <= b for a, b in exams):
            kind, periods = "exam", 0
        else:
            kind = "working"
            periods = cal["periods"]["saturday" if d.isoweekday() == 6 else "weekday"]
        out.append(CalendarDay(date=d, day_type=kind, periods=periods))
        d += timedelta(days=1)
    return out


# ---------------------------------------------------------------- AI budget and client
class DailyBudget:
    """Process-wide AI call counter (shared by every session of this app)."""

    def __init__(self, limit: int = DAILY_AI_LIMIT) -> None:
        self.limit = limit
        self._lock = threading.Lock()
        self._day = ""
        self._used = 0

    def used(self) -> int:
        with self._lock:
            return self._used if self._day == _today() else 0

    def take(self) -> bool:
        with self._lock:
            if self._day != _today():
                self._day, self._used = _today(), 0
            if self._used >= self.limit:
                return False
            self._used += 1
            return True


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


T = TypeVar("T", bound=BaseModel)


class Ask(Protocol):
    def __call__(
        self,
        prompt: PromptRef,
        inputs: dict[str, str],
        schema: type[T],
        *,
        key: str,
        files: Sequence[tuple[bytes, str]] = (),
    ) -> T: ...


@dataclass
class CallRecord:
    """What the demo logs per AI call (rule 6): never the prompt or the answer."""

    prompt: str
    model: str
    key: str
    ok: bool
    tokens_in: int = 0
    tokens_out: int = 0
    seconds: float = 0.0
    error: str = ""


class GeminiAsk:
    """One structured Gemini call per request, like viit_llm.transport (google-genai SDK)."""

    def __init__(self, api_key: str, model: str, on_call: Callable[[CallRecord], None]) -> None:
        from google import genai
        from google.genai import types

        self._types = types
        self._client = genai.Client(
            api_key=api_key, http_options=types.HttpOptions(timeout=120_000)
        )
        self.model = model
        self._on_call = on_call

    def __call__(
        self,
        prompt: PromptRef,
        inputs: dict[str, str],
        schema: type[T],
        *,
        key: str,
        files: Sequence[tuple[bytes, str]] = (),
    ) -> T:
        from google.genai import errors

        types = self._types
        contents: list[Any] = [types.Part.from_bytes(data=d, mime_type=m) for d, m in files]
        contents.append(prompt.render(inputs))
        name = f"{prompt.name}/{prompt.version}"
        started = time.monotonic()
        config = types.GenerateContentConfig(
            response_mime_type="application/json", response_schema=schema, temperature=0
        )
        try:
            for wait in (3, 8, 0):  # the service is often briefly busy (500/503)
                try:
                    response = self._client.models.generate_content(
                        model=self.model, contents=contents, config=config
                    )
                    break
                except errors.ClientError:
                    raise
                except Exception:  # 5xx or a dropped connection: retry twice
                    if not wait:
                        raise
                    time.sleep(wait)
            value = schema.model_validate_json(response.text or "")
        except errors.APIError as exc:
            self._on_call(CallRecord(name, self.model, key, False, error=f"HTTP {exc.code}"))
            if exc.code == 429:
                raise DemoError(
                    "The free Gemini quota is used up for now. Use “Show sample result”."
                ) from None
            raise DemoError(f"The AI service failed (HTTP {exc.code}). Try again.") from None
        except (OSError, RuntimeError) as exc:
            self._on_call(CallRecord(name, self.model, key, False, error=type(exc).__name__))
            raise DemoError("The AI service could not be reached. Try again.") from None
        except ValueError:
            self._on_call(CallRecord(name, self.model, key, False, error="invalid response"))
            raise DemoError("The AI answer did not match the schema. Try again.") from None
        meta = response.usage_metadata
        self._on_call(
            CallRecord(
                name,
                self.model,
                key,
                True,
                tokens_in=(meta.prompt_token_count or 0) if meta else 0,
                tokens_out=(meta.candidates_token_count or 0) if meta else 0,
                seconds=round(time.monotonic() - started, 1),
            )
        )
        return value


class BudgetedAsk:
    """Counts every AI call against the session limit (10) and the daily limit (100)."""

    def __init__(self, inner: Ask, counter: dict[str, int], daily: DailyBudget) -> None:
        self.inner, self.counter, self.daily = inner, counter, daily

    def __call__(
        self,
        prompt: PromptRef,
        inputs: dict[str, str],
        schema: type[T],
        *,
        key: str,
        files: Sequence[tuple[bytes, str]] = (),
    ) -> T:
        if self.counter.get("used", 0) >= SESSION_AI_LIMIT:
            raise DemoError(
                f"This demo session has used its {SESSION_AI_LIMIT} AI calls. "
                "Use “Show sample result” to see the rest of the flow."
            )
        if not self.daily.take():
            raise DemoError(
                f"The demo's {DAILY_AI_LIMIT} AI calls for today are used up. "
                "Use “Show sample result”, or come back tomorrow."
            )
        self.counter["used"] = self.counter.get("used", 0) + 1
        return self.inner(prompt, inputs, schema, key=key, files=files)


class CachedAsk:
    """Replays stored model answers ("Show sample result"); the rules still run in code."""

    def __init__(self, cached: dict[str, Any]) -> None:
        self._cached = cached

    def __call__(
        self,
        prompt: PromptRef,
        inputs: dict[str, str],
        schema: type[T],
        *,
        key: str,
        files: Sequence[tuple[bytes, str]] = (),
    ) -> T:
        stored = self._cached.get(f"{prompt.name}/{prompt.version}", {}).get(key)
        if stored is None:
            raise DemoError("No sample result is stored for this step.")
        return schema.model_validate(stored)


class RecordingAsk:
    """Wraps a real Ask and keeps every answer (used once to build samples/cached.json)."""

    def __init__(self, inner: Ask, store: dict[str, Any] | None = None) -> None:
        self.inner = inner
        self.store: dict[str, Any] = store or {}

    def __call__(
        self,
        prompt: PromptRef,
        inputs: dict[str, str],
        schema: type[T],
        *,
        key: str,
        files: Sequence[tuple[bytes, str]] = (),
    ) -> T:
        done = self.store.get(f"{prompt.name}/{prompt.version}", {}).get(key)
        if done is not None:
            return schema.model_validate(done)
        value = self.inner(prompt, inputs, schema, key=key, files=files)
        self.store.setdefault(f"{prompt.name}/{prompt.version}", {})[key] = value.model_dump(
            mode="json"
        )
        return value


# ---------------------------------------------------------------- PDFs
def pdf_pages(data: bytes) -> list[str]:
    if len(data) > MAX_UPLOAD_BYTES:
        raise DemoError("PDFs in the demo are limited to 2 MB.")
    if not data.startswith(b"%PDF-"):
        raise DemoError("That file is not a PDF.")
    try:
        reader = PdfReader(io.BytesIO(data))
        if len(reader.pages) > 40:
            raise DemoError("PDFs in the demo are limited to 40 pages.")
        return [p.extract_text() or "" for p in reader.pages]
    except DemoError:
        raise
    except Exception:  # pypdf raises many types on broken files
        raise DemoError("That PDF could not be read.") from None


# ---------------------------------------------------------------- 1. syllabus
def extract_syllabus(ask: Ask, pdf: bytes) -> SyllabusContent:
    pages = pdf_pages(pdf)  # validates the file before any AI call
    del pages
    result = ask(
        SYLLABUS_EXTRACTION_V1, {}, SyllabusExtractionV1, key="syllabus",
        files=[(pdf, "application/pdf")],
    )  # fmt: skip
    return SyllabusContent.from_extraction(result)


def syllabus_report(content: SyllabusContent, pdf: bytes, course_code: str) -> ValidationReport:
    text = "\n".join(pdf_pages(pdf)).strip() or None
    return validate_syllabus(content, expected_course_code=course_code, text_layer=text)


def unit_refs(content: SyllabusContent) -> list[UnitRef]:
    return [
        UnitRef(
            id=f"u{i + 1}",
            number=u.number or i + 1,
            title=u.title,
            topics=[
                TopicRef(id=f"u{i + 1}t{k + 1}", title=t.title, hours=t.hours or 0.0)
                for k, t in enumerate(u.topics)
            ],
        )
        for i, u in enumerate(content.units)
    ]


def co_lines(content: SyllabusContent) -> str:
    return "\n".join(f"{c.code}: {c.statement}" for c in content.course_outcomes)


# ---------------------------------------------------------------- 2. CO-PO
def suggest_co_po(
    ask: Ask, content: SyllabusContent, outcomes: list[dict[str, str]]
) -> list[CoPoCell]:
    result = ask(
        CO_PO_SUGGESTION_V1,
        {
            "course_title": content.course_title or "",
            "course_outcomes": co_lines(content),
            "outcomes": "\n".join(f"{o['code']}: {o['statement']}" for o in outcomes),
        },
        CoPoSuggestionV1,
        key="matrix",
    )
    cos = {c.code.strip().upper() for c in content.course_outcomes}
    outs = {o["code"].upper() for o in outcomes}
    kept: dict[tuple[str, str], CoPoCell] = {}
    for m in result.mappings:  # Python keeps only valid, unique cells
        co, out = (m.co_code or "").strip().upper(), (m.outcome_code or "").strip().upper()
        if co in cos and out in outs and m.level in (0, 1, 2, 3) and (co, out) not in kept:
            kept[(co, out)] = CoPoCell(
                co_code=co, outcome_code=out, level=m.level,
                justification=(m.justification or "").strip()[:300], set_by="ai",
            )  # fmt: skip
    return list(kept.values())


def co_po_check(
    cells: list[CoPoCell], content: SyllabusContent, outcomes: list[dict[str, str]]
) -> tuple[dict[str, float | None], ValidationReport]:
    codes = [o["code"] for o in outcomes]
    return (
        compute_averages(cells, codes, method="mean_nonzero"),
        validate_matrix(cells, [c.code for c in content.course_outcomes], codes),
    )


# ---------------------------------------------------------------- 3. lesson plan
def allocate_plan(content: SyllabusContent, seed: dict[str, Any]) -> Allocation:
    cal = seed["calendar"]
    return allocate(
        unit_refs(content),
        calendar_days(cal),
        [TimetableSlot(**t) for t in seed["timetable"]],
        start=date.fromisoformat(cal["start"]),
        last_instruction=date.fromisoformat(cal["last_instruction"]),
    )


def books(content: SyllabusContent) -> list[str]:
    return [*content.textbooks, *content.reference_books]


def draft_unit(
    ask: Ask,
    content: SyllabusContent,
    allocation: Allocation,
    unit_index: int,
    methods: list[str],
    notes: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """One AI call for one unit's sessions; only session numbers of that unit are kept."""
    unit = unit_refs(content)[unit_index]
    titles = {t.id: t.title for t in unit.topics}
    sessions = [s for s in allocation.sessions if s.unit_index == unit_index]
    lines = [
        f"Session {s.session_no} | {s.date} | "
        + (
            "Buffer/revision for this unit"
            if s.is_buffer
            else "Topic: " + "; ".join(titles.get(t, t) for t in s.topic_ids)
        )
        for s in sessions
    ]
    repair = (
        "\nYour previous draft for this unit had these problems. Fix all of them and keep "
        "everything else:\n" + "\n".join(f"- {n}" for n in notes)
        if notes
        else ""
    )
    result = ask(
        LESSON_PLAN_UNIT_V1,
        {
            "course_title": content.course_title or "",
            "unit": f"Unit {unit.number}: {unit.title}",
            "sessions": "\n".join(lines),
            "course_outcomes": co_lines(content),
            "books": "\n".join(f"- {b}" for b in books(content)) or "(none)",
            "methods": ", ".join(methods),
            "repair_notes": repair,
        },
        LessonPlanUnitV1,
        key=f"unit-{unit_index}",
    )
    allowed = {s.session_no for s in sessions}
    out: dict[str, dict[str, Any]] = {}
    for d in result.sessions:
        if d.session_no in allowed:
            out[str(d.session_no)] = {
                "objective": d.objective, "method": d.method, "activity": d.activity,
                "co_codes": list(d.co_codes), "references": list(d.references),
            }  # fmt: skip
    return out


def plan_sessions(
    allocation: Allocation, content: SyllabusContent, drafts: dict[str, dict[str, Any]]
) -> list[PlanSession]:
    units = unit_refs(content)
    titles = {t.id: t.title for u in units for t in u.topics}
    out = []
    for a in allocation.sessions:
        d = drafts.get(str(a.session_no), {})
        out.append(
            PlanSession(
                **a.model_dump(),
                title=(
                    f"Revision: {units[a.unit_index].title}"
                    if a.is_buffer
                    else "; ".join(titles[t] for t in a.topic_ids)
                ),
                objective=d.get("objective"),
                method=d.get("method"),
                activity=d.get("activity"),
                co_codes=list(d.get("co_codes") or []),
                references=list(d.get("references") or []),
            )
        )
    return out


def plan_report(
    allocation: Allocation,
    content: SyllabusContent,
    drafts: dict[str, dict[str, Any]],
    methods: list[str],
) -> ValidationReport:
    return validate_lesson_plan(
        allocation,
        plan_sessions(allocation, content, drafts),
        unit_refs(content),
        co_codes=[c.code for c in content.course_outcomes],
        textbooks=books(content),
        methods=methods,
    )


# ---------------------------------------------------------------- 4. question paper (sealed)
def paper_context(content: SyllabusContent, seed: dict[str, Any]) -> dict[str, Any]:
    spec = BlueprintSpec.model_validate(seed["blueprint"]["spec"])
    units = [
        {"number": u.number, "title": u.title, "topics": ", ".join(t.title for t in u.topics)}
        for u in unit_refs(content)
    ]
    cos = [{"code": c.code, "statement": c.statement} for c in content.course_outcomes]
    slots = plan_slots(spec, [c["code"] for c in cos], [u["number"] for u in units])
    return {
        "course_title": content.course_title or "",
        "spec": spec.model_dump(mode="json"),
        "units": units,
        "course_outcomes": cos,
        "bank": seed["question_bank"],
        "slots": [asdict(s) for s in slots],
    }


def slot_prompt_inputs(
    ctx: dict[str, Any], todo: list[dict[str, Any]], notes: list[str]
) -> dict[str, str]:
    units = {u["number"]: u for u in ctx["units"]}
    cos = {c["code"]: c["statement"] for c in ctx["course_outcomes"]}
    levels = {sl["bloom_level"] for sl in todo}
    bank = [b for b in ctx["bank"] if b["bloom_level"] in levels][:BANK_EXAMPLES]
    return {
        "course_title": ctx["course_title"],
        "units": "\n".join(
            f"Unit {u['number']}: {u['title']} ({u['topics']})" for u in ctx["units"]
        ),
        "course_outcomes": "\n".join(f"{k}: {v}" for k, v in cos.items()),
        "bank": "\n".join(
            f"- [unit {b['unit_number']}, {b['co_code']}, {b['bloom_level']}] {b['text']}"
            for b in bank
        )
        or "(none)",
        "slots": "\n".join(
            f"[{sl['id']}] {sl['part']}, {sl['marks']} marks | unit "
            f"{sl['unit_number']}: {units.get(sl['unit_number'], {}).get('title', '')}"
            f" | {sl['co_code']}: {cos.get(sl['co_code'], '')} | Bloom's "
            f"{sl['bloom_level']} ({LEVEL_NAMES.get(sl['bloom_level'], '')})"
            for sl in todo
        ),
        "repair_notes": (
            "\nThe previous draft of these slots had these problems; fix them:\n"
            + "\n".join(f"- {m}" for m in notes)
        )
        if notes
        else "",
    }


def draft_paper(
    ask: Ask,
    ctx: dict[str, Any],
    questions: dict[str, dict[str, Any]],
    todo_ids: list[str] | None = None,
    notes: list[str] | None = None,
    round_no: int = 0,
) -> dict[str, dict[str, Any]]:
    """Two sealed calls: write the text for the slots, then tag every question blind."""
    todo = [sl for sl in ctx["slots"] if todo_ids is None or sl["id"] in todo_ids]
    texts = ask(
        QUESTION_PAPER_SLOTS_V2,
        slot_prompt_inputs(ctx, todo, notes or []),
        QuestionPaperSlotsV2,
        key=f"round-{round_no}",
    )
    written = {d.slot_id.strip().upper(): d.text.strip() for d in reversed(texts.questions)}
    out = dict(questions)
    for sl in todo:  # everything but the text comes from the plan
        out[sl["id"]] = {
            "part": sl["part"], "slot": sl["slot"], "text": written.get(sl["id"], ""),
            "marks": sl["marks"], "unit_number": sl["unit_number"], "co_code": sl["co_code"],
            "bloom_level": sl["bloom_level"],
        }  # fmt: skip
    out = {sl["id"]: out[sl["id"]] for sl in ctx["slots"] if sl["id"] in out}
    return tag_paper(ask, ctx, out, round_no)


def tag_paper(
    ask: Ask, ctx: dict[str, Any], questions: dict[str, dict[str, Any]], round_no: int = 0
) -> dict[str, dict[str, Any]]:
    keys = list(questions)
    tags = ask(
        QUESTION_TAG_V1,
        {
            "course_outcomes": "\n".join(
                f"{c['code']}: {c['statement']}" for c in ctx["course_outcomes"]
            ),
            "questions": "\n".join(f"[{i}] {questions[k]['text']}" for i, k in enumerate(keys)),
        },
        QuestionTagV1,
        key=f"round-{round_no}",
    )
    out = {k: dict(v) for k, v in questions.items()}
    valid_cos = {c["code"] for c in ctx["course_outcomes"]}
    for t in tags.tags:
        if 0 <= t.index < len(keys):
            q = out[keys[t.index]]
            q["tagged_bloom"] = t.bloom_level if t.bloom_level in BLOOM else None
            q["tagged_co"] = t.co_code if t.co_code in valid_cos else None
    return out


def review_paper(
    ctx: dict[str, Any], questions: dict[str, dict[str, Any]]
) -> tuple[ValidationReport, list[str], list[str]]:
    """Python decides: (report, slots to ask again, repair notes)."""
    report = check_paper(
        [PaperQuestion(**q) for q in questions.values()],
        BlueprintSpec.model_validate(ctx["spec"]),
        [c["code"] for c in ctx["course_outcomes"]],
        [u["number"] for u in ctx["units"]],
        trust_tags=False,
    )
    by_path = {f"parts[{sl['part_index']}].slot[{sl['slot']}]": sl["id"] for sl in ctx["slots"]}
    redo = {by_path[i.path] for i in report.errors if i.path in by_path}
    notes = [i.message for i in report.errors if i.path in by_path]
    missing = [sl["id"] for sl in ctx["slots"] if sl["id"] not in questions]
    redo.update(missing)
    for sid, q in questions.items():
        if q.get("tagged_bloom") and q["tagged_bloom"] != q["bloom_level"]:
            redo.add(sid)
            notes.append(
                f"[{sid}] reads as {q['tagged_bloom']}; it must ask for {q['bloom_level']} "
                f"({LEVEL_NAMES.get(q['bloom_level'], '')})."
            )
    return report, sorted(redo), notes


# ---------------------------------------------------------------- 5. lecture material
def notes_chunks(pdf: bytes) -> list[tuple[int, str]]:
    return chunk_text(pdf_pages(pdf))


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def retrieve(
    chunks: list[tuple[int, str]], query: str, title: str, k: int = TOP_K
) -> list[dict[str, Any]]:
    """Keyword-overlap retrieval (the full app uses pgvector embeddings)."""
    q = _words(query)
    scored = sorted(
        ((len(q & _words(text)), -n, page, text) for n, (page, text) in enumerate(chunks)),
        reverse=True,
    )
    picked = [s for s in scored if s[0] > 0][:k] or scored[:k]
    picked.sort(key=lambda s: -s[1])  # back to document order
    return [
        {"key": f"S{i + 1}", "source_title": title, "page": page, "text": text}
        for i, (_, _, page, text) in enumerate(picked)
    ]


def excerpts_block(sources: list[dict[str, Any]]) -> str:
    lines = []
    for s in sources:
        text = _MARKERS.sub(" ", s["text"])[:EXCERPT_MAX]
        page = f", page {s['page']}" if s.get("page") else ""
        lines.append(f"[{s['key']}] ({s['source_title']}{page})\n{text}")
    return "\n\n".join(lines)


def draft_lecture(
    ask: Ask,
    content: SyllabusContent,
    unit_index: int,
    topic: str,
    sources: list[dict[str, Any]],
    notes: list[str] | None = None,
    attempt: int = 0,
) -> LectureMaterialV1:
    unit = unit_refs(content)[unit_index]
    return ask(
        LECTURE_MATERIAL_V1,
        {
            "course_title": content.course_title or "",
            "unit": f"Unit {unit.number}: {unit.title}",
            "topic": topic,
            "course_outcomes": co_lines(content) or "(none)",
            "excerpts": excerpts_block(sources),
            "counts": f"{MIN_SECTIONS + 1}-{MAX_SECTIONS // 2} sections; the quiz has "
            f"{MIN_QUIZ}-{min(MAX_QUIZ, 10)} questions.",
            "repair_notes": (
                "\nThe previous draft had these problems; fix them:\n"
                + "\n".join(f"- {m}" for m in notes)
            )
            if notes
            else "",
        },
        LectureMaterialV1,
        key=f"unit-{unit_index}-{attempt}",
    )


def lecture_report(content: LectureMaterialV1, sources: list[dict[str, Any]]) -> ValidationReport:
    return check_material(
        content, [s["key"] for s in sources], {s["key"]: s["text"] for s in sources}
    )


# ---------------------------------------------------------------- 6. resources
def clean_text(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", _TAGS.sub(" ", str(value or ""))).strip()
    text = "".join(ch for ch in text if ch.isprintable())
    return text[: limit - 1] + "…" if len(text) > limit else text


def wikipedia_search(queries: list[str], limit: int = 5) -> list[Candidate]:
    """Fixed host (no user-supplied URL is fetched here); results are untrusted text."""
    out: list[Candidate] = []
    headers = {"User-Agent": user_agent("") + " streamlit-demo"}
    with httpx.Client(timeout=8.0, headers=headers) as client:
        for n, q in enumerate(queries):
            if n:
                time.sleep(1.0)  # Wikimedia: about 10 unidentified searches a minute
            r = client.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query", "list": "search", "srsearch": q, "srlimit": limit,
                    "srprop": "snippet", "format": "json", "formatversion": 2,
                },
            )  # fmt: skip
            if r.status_code == 429:
                time.sleep(min(float(r.headers.get("retry-after", "5") or 5), 10.0))
                r = client.get(r.request.url)
            if r.status_code == 429:
                raise DemoError("Wikipedia is rate-limiting the demo. Use “Show sample result”.")
            r.raise_for_status()
            for page in r.json().get("query", {}).get("search", []):
                title = str(page.get("title", ""))
                out.append(
                    Candidate(
                        source=Source.WIKIPEDIA,
                        external_id=str(page.get("pageid")),
                        url="https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_")),
                        type=ResourceType.ARTICLE,
                        title=clean_text(title, 200),
                        description=clean_text(page.get("snippet"), 400),
                        language="en",
                        query=q,
                    )
                )
    return out


def unit_queries(unit: UnitRef) -> list[str]:
    topics = [t.title for t in unit.topics][:2]
    queries = [unit.title] + [t for t in topics if t.lower() not in unit.title.lower()]
    return queries[:3]


def check_links(urls: list[str]) -> list[str]:
    """The worker's SSRF-guarded checker (private/loopback/metadata addresses are refused)."""
    if not urls:
        return []
    run = LinkCheckRun(LinkChecker(user_agent=user_agent(""), timeout_s=5.0))
    return [r.status.value for r in asyncio.run(run.check_many(urls))]


def candidates_block(candidates: list[dict[str, Any]]) -> str:
    def untrusted(value: str, limit: int) -> str:
        return _MARKERS.sub(" ", clean_text(value, limit)).replace('"', "'")

    return (
        "\n".join(
            f"[{i}] type={c['type']} | source={c['source']} | "
            f'title: "{untrusted(c["title"], 160)}" | '
            f'about: "{untrusted(c.get("description") or "", 280)}"'
            for i, c in enumerate(candidates)
        )
        or "(no candidates)"
    )


def rank_unit(
    ask: Ask,
    content: SyllabusContent,
    unit_index: int,
    candidates: list[dict[str, Any]],
    taken: Collection[str] = (),
) -> list[dict[str, Any]]:
    """AI scores the candidates; Python picks 3-6 with at least one text resource, skipping
    resources already listed for another unit (`taken`: dedupe keys)."""
    unit = unit_refs(content)[unit_index]
    result = ask(
        RESOURCE_RANK_V1,
        {
            "course_title": content.course_title or "",
            "unit": f"Unit {unit.number}: {unit.title}",
            "topics": "\n".join(f"- {t.title}" for t in unit.topics),
            "course_outcomes": co_lines(content),
            "candidates": candidates_block(candidates),
        },
        ResourceRankV1,
        key=f"unit-{unit_index}",
    )
    valid_cos = {c.code for c in content.course_outcomes}
    ranked = {r.index: r for r in result.ranked if 0 <= r.index < len(candidates)}
    order = [i for i, r in sorted(ranked.items(), key=lambda kv: -kv[1].score)]
    order = [
        i
        for i in order
        if ranked[i].score >= MIN_SCORE and dedupe_key(candidates[i]["url"]) not in taken
    ]
    chosen = [next((i for i in order if candidates[i]["type"] in _TEXT), None)]
    chosen = [i for i in chosen if i is not None]
    for i in order:
        if len(chosen) >= TARGET_PER_UNIT:
            break
        if i not in chosen:
            chosen.append(i)
    return [
        candidates[i]
        | {
            "unit_index": unit_index,
            "score": round(ranked[i].score, 2),
            "co_codes": [c for c in ranked[i].co_codes if c in valid_cos],
            "reason": clean_text(ranked[i].reason, 300),
        }
        for i in chosen
    ]


_TEXT = {t.value for t in TEXT_TYPES}


def gather_candidates(unit: UnitRef) -> list[dict[str, Any]]:
    kept, _ = filter_candidates(wikipedia_search(unit_queries(unit)), ResourceRules())
    seen: set[str] = set()
    out = []
    for c in kept:
        if c.url not in seen:
            seen.add(c.url)
            out.append(c.model_dump(mode="json"))
    return out[:12]


def resources_report(items: list[dict[str, Any]], unit_count: int) -> ValidationReport:
    return check_list(
        [
            ListItem(
                unit_index=it["unit_index"],
                type=ResourceType(it["type"]),
                url=it["url"],
                link_status=LinkStatus(it.get("link_status", "unchecked")),
                language=it.get("language"),
            )
            for it in items
        ],
        unit_count,
        ResourceRules(),
    )


# ---------------------------------------------------------------- approvals and access
@dataclass
class Item:
    """One deliverable's state. Data lives only in this browser session."""

    status: str = "empty"  # empty -> draft -> submitted -> approved | changes_requested
    version: int = 1
    data: dict[str, Any] = field(default_factory=dict)
    submitted_by: str = ""
    comment: str = ""
    source: str = ""  # "ai" | "sample"


def can_view(role: str, item: str, status: str) -> bool:
    if item in SEALED:
        return role in ("Faculty", "HoD")
    if role == "IQAC":
        return item in IQAC_ITEMS and status in ("approved", "confirmed")
    return True


def can_edit(role: str, status: str) -> bool:
    return role == "Faculty" and status in ("empty", "draft", "changes_requested")


def transition(
    item_key: str, it: Item, action: str, role: str, *, rules_passed: bool, comment: str = ""
) -> str:
    """The only way a status changes. Returns the audit detail (no document content)."""
    user = USERS[role]
    if action in ("confirm", "submit"):
        if role != "Faculty":
            raise DemoError("Only faculty can submit their own drafts.")
        if it.status not in ("draft", "changes_requested"):
            raise DemoError("Only a draft can be submitted.")
        if not rules_passed:
            raise DemoError("Fix the rule errors first: the code checks must pass.")
        if action == "confirm" and item_key not in CONFIRM_ONLY:
            raise DemoError("This item needs HoD approval.")
        it.status = "confirmed" if action == "confirm" else "submitted"
        it.submitted_by, it.comment = user, ""
        return f"v{it.version} {it.status}"
    if action in ("approve", "request_changes"):
        if role != "HoD":
            raise DemoError("Only the HoD can approve or request changes.")
        if it.status != "submitted":
            raise DemoError("Only a submitted item can be reviewed.")
        if it.submitted_by == user:
            raise DemoError("No one approves their own work.")
        if action == "request_changes":
            if not comment.strip():
                raise DemoError("A comment is required when requesting changes.")
            it.status, it.comment = "changes_requested", comment.strip()[:500]
            return f"v{it.version} changes requested (comment {len(it.comment)} chars)"
        if not rules_passed:
            raise DemoError("The rules no longer pass; request changes instead.")
        it.status = "approved"
        return f"v{it.version} approved"
    if action == "new_version":
        if role != "Faculty" or it.status not in ("approved", "confirmed"):
            raise DemoError("Only faculty can start a new version of a locked item.")
        it.version += 1
        it.status = "draft"
        return f"v{it.version} started (v{it.version - 1} stays locked)"
    raise DemoError(f"Unknown action {action!r}.")


# ---------------------------------------------------------------- Word files (python-docx)
def _docx(title: str, subtitle: str, watermark: str = "") -> Any:
    doc = Document()
    sec = doc.sections[0]
    banner = "SYNTHETIC DEMO DATA. Not an official VIIT document."
    sec.header.paragraphs[0].text = f"{watermark}  |  {banner}" if watermark else banner
    if watermark:
        sec.footer.paragraphs[0].text = watermark
    doc.add_heading(title, level=0)
    doc.add_paragraph(subtitle)
    return doc


def _bytes(doc: Any) -> bytes:
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _table(doc: Any, header: list[str], rows: list[list[str]]) -> None:
    t = doc.add_table(rows=1, cols=len(header))
    t.style = "Table Grid"
    for cell, text in zip(t.rows[0].cells, header, strict=True):
        cell.text = text
    for row in rows:
        for cell, text in zip(t.add_row().cells, row, strict=True):
            cell.text = text


def lesson_plan_docx(
    content: SyllabusContent, sessions: list[PlanSession], status: str, version: int
) -> bytes:
    doc = _docx(
        f"Lesson plan: {content.course_code} {content.course_title}",
        f"Version {version} ({status}). Placeholder layout: TODO(VIIT) #1 real template.",
    )
    _table(
        doc,
        ["#", "Date", "Topic", "Objective", "Method", "COs"],
        [
            [str(s.session_no), s.date.isoformat(), s.title, s.objective or "", s.method or "",
             ", ".join(s.co_codes)]
            for s in sessions
        ],
    )  # fmt: skip
    return _bytes(doc)


def co_po_docx(
    content: SyllabusContent,
    cells: list[CoPoCell],
    outcomes: list[str],
    averages: dict[str, float | None],
) -> bytes:
    doc = _docx(f"CO–PO matrix: {content.course_code}", "Levels 0-3; averages computed in code.")  # noqa: RUF001
    level = {(c.co_code, c.outcome_code): c.level for c in cells}
    rows = [
        [co.code, *[str(level.get((co.code, o), "") or "-") for o in outcomes]]
        for co in content.course_outcomes
    ]
    rows.append(["Average", *[f"{averages.get(o) or '-'}" for o in outcomes]])
    _table(doc, ["CO", *outcomes], rows)
    return _bytes(doc)


def question_paper_docx(
    ctx: dict[str, Any], questions: dict[str, dict[str, Any]], who: str
) -> bytes:
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    mark = f"CONFIDENTIAL · {who} · {stamp} · synthetic demo"
    spec = ctx["spec"]
    doc = _docx(
        f"Question paper: {ctx['course_title']}",
        f"Duration {spec['duration_minutes']} minutes. Blueprint is a placeholder (TODO(VIIT) #2).",
        watermark=mark,
    )
    for part in spec["parts"]:
        doc.add_heading(f"{part['name']} ({part['count']} × {part['marks_each']} marks)", 1)  # noqa: RUF001
        if part.get("instructions"):
            doc.add_paragraph(part["instructions"])
        for sid, q in questions.items():
            if q["part"] == part["name"]:
                doc.add_paragraph(
                    f"{sid}. {q['text']}  [{q['marks']} marks | {q['co_code']} | "
                    f"{q['bloom_level']}]"
                )
    return _bytes(doc)


def lecture_docx(
    title: str, content: LectureMaterialV1, sources: list[dict[str, Any]], *, answers: bool
) -> bytes:
    if answers:
        doc = _docx(f"Answer key: {title}", "Faculty only. Do not share with students.")
        for n, q in enumerate(content.quiz, start=1):
            right = q.options[q.answer_index] if 0 <= q.answer_index < len(q.options) else "?"
            doc.add_paragraph(f"{n}. {right}. {q.explanation} [{', '.join(q.cites)}]")
        return _bytes(doc)
    doc = _docx(f"Lecture notes: {title}", "Drafted only from the cited course PDF passages.")
    for sec in content.notes:
        doc.add_heading(sec.heading, 1)
        doc.add_paragraph(sec.body)
        doc.add_paragraph(f"Sources: {', '.join(sec.cites)}")
    doc.add_heading("Slide outline", 1)
    for n, s in enumerate(content.slides, start=1):
        doc.add_paragraph(f"{n}. {s.title}")
        for b in s.bullets:
            doc.add_paragraph(b, style="List Bullet")
    doc.add_heading("Quiz", 1)
    for n, q in enumerate(content.quiz, start=1):
        doc.add_paragraph(f"{n}. {q.question}")
        for letter, opt in zip("abcdef", q.options, strict=False):
            doc.add_paragraph(f"({letter}) {opt}")
    doc.add_heading("Sources", 1)
    for s in sources:
        doc.add_paragraph(f"[{s['key']}] {s['source_title']}, page {s['page']}")
    return _bytes(doc)


def resources_docx(content: SyllabusContent, items: list[dict[str, Any]]) -> bytes:
    doc = _docx(f"Resources: {content.course_code} {content.course_title}", "Links checked.")
    _table(
        doc,
        ["Unit", "Title", "Type", "Link", "Status"],
        [
            [str(it["unit_index"] + 1), it["title"], it["type"], it["url"],
             it.get("link_status", "")]
            for it in items
        ],
    )  # fmt: skip
    return _bytes(doc)
