"""Module 2: question paper drafting (LangGraph, SEALED lane).

    load_context (Python plans every slot: part, marks, unit, CO, Bloom's level)
    -> draft (one sealed call: question TEXT for the slots to write) -> tag (one sealed BLIND
    call) -> validate (Python, viit_rules.blueprint, the plan decides) -> re-ask only the
    failing slots or those the tagger reads at another level (max 2) -> save (worker_exam)

Sealed lane rules applied here:
- question text exists only in this process's memory and in the exam schema: the graph runs
  WITHOUT a checkpointer (checkpoints live in ops), LLM calls are sealed (ops.llm_calls
  keeps metadata only, no prompt/response, no reuse cache), logs carry ids and counts only;
- exam tables are written only through deps.exam_pool (role worker_exam);
- marks, counts and the slots come from the blueprint, never from the model.
A retried job starts again from scratch (sealed calls are never reused).
"""

from __future__ import annotations

from typing import Any, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from psycopg.types.json import Jsonb
from viit_core.logging import get_logger
from viit_llm.errors import LlmError
from viit_llm.prompts import QUESTION_PAPER_SLOTS_V2, QUESTION_TAG_V1
from viit_rules.blueprint import BLOOM, BlueprintSpec, PaperQuestion, check_paper, plan_slots
from viit_schemas.llm.question_paper_slots import QuestionPaperSlotsV2
from viit_schemas.llm.question_tag import QuestionTagV1
from viit_schemas.syllabus import ValidationReport

from viit_worker.deps import WorkerDeps
from viit_worker.jobs import JobFailedError, authorize_requester, fetch_all, fetch_one

log = get_logger("viit_worker.question_paper")

GRAPH_NAME = "paper_generate"
MAX_REPAIR_ROUNDS = 2
BANK_EXAMPLES = 12


class PaperState(TypedDict, total=False):
    execution_id: str
    offering_id: str
    syllabus_version_id: str
    blueprint_id: str
    synthetic: bool
    context: dict[str, Any]
    questions: dict[str, dict[str, Any]]  # slot id "A1" -> question (in memory only)
    redo_slots: list[str]
    round: int
    report: dict[str, Any]
    paper_id: str
    outcome: str


LEVEL_NAMES = {
    "L1": "remember", "L2": "understand", "L3": "apply",
    "L4": "analyse", "L5": "evaluate", "L6": "create",
}  # fmt: skip


# ---------------------------------------------------------------- pure steps (evals reuse them)
def slot_prompt_inputs(
    ctx: dict[str, Any], todo: list[dict[str, Any]], notes: list[str]
) -> dict[str, str]:
    """Inputs for question_paper_slots/v1: the slots to write (all decided by Python)."""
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


def apply_slot_texts(
    ctx: dict[str, Any],
    questions: dict[str, dict[str, Any]],
    todo: list[dict[str, Any]],
    texts: QuestionPaperSlotsV2,
) -> dict[str, dict[str, Any]]:
    """Put the model's text into the planned slots; everything else comes from the plan.
    A slot the model skipped stays empty (EMPTY_QUESTION -> asked again)."""
    slots = {sl["id"]: sl for sl in ctx["slots"]}
    out = dict(questions)
    written = {d.slot_id.strip().upper(): d.text.strip() for d in reversed(texts.questions)}
    for sl in todo:
        out[sl["id"]] = {
            "part": sl["part"],
            "slot": sl["slot"],
            "text": written.get(sl["id"], ""),
            "marks": sl["marks"],
            "unit_number": sl["unit_number"],
            "co_code": sl["co_code"],
            "bloom_level": sl["bloom_level"],
        }
    assert set(out) <= set(slots)  # noqa: S101 - only planned slots ever exist
    return out


def apply_tags(
    ctx: dict[str, Any], questions: dict[str, dict[str, Any]], tags: QuestionTagV1
) -> dict[str, dict[str, Any]]:
    out = {k: dict(v) for k, v in questions.items()}
    keys = list(out)
    valid_cos = {c["code"] for c in ctx["course_outcomes"]}
    for t in tags.tags:
        if 0 <= t.index < len(keys):
            q = out[keys[t.index]]
            q["tagged_bloom"] = t.bloom_level if t.bloom_level in BLOOM else None
            q["tagged_co"] = t.co_code if t.co_code in valid_cos else None
    return out


def review(
    ctx: dict[str, Any], questions: dict[str, dict[str, Any]]
) -> tuple[ValidationReport, list[str], list[str]]:
    """Python decides: (report, slots to ask again, repair notes). A slot is asked again when
    it fails a check or the blind tagger reads it at another Bloom's level."""
    report = check_paper(
        [PaperQuestion(**q) for q in questions.values()],
        BlueprintSpec.model_validate(ctx["spec"]),
        [c["code"] for c in ctx["course_outcomes"]],
        [u["number"] for u in ctx["units"]],
        trust_tags=False,  # the plan (Python) decides level and CO
    )
    by_path = {f"parts[{sl['part_index']}].slot[{sl['slot']}]": sl["id"] for sl in ctx["slots"]}
    redo = {by_path[i.path] for i in report.errors if i.path in by_path}
    notes = [i.message for i in report.errors if i.path in by_path]
    for sid, q in questions.items():
        if q.get("tagged_bloom") and q["tagged_bloom"] != q["bloom_level"]:
            redo.add(sid)  # the text does not ask for the planned level
            notes.append(
                f"[{sid}] reads as {q['tagged_bloom']}; it must ask for {q['bloom_level']} "
                f"({LEVEL_NAMES.get(q['bloom_level'], '')})."
            )
    return report, sorted(redo), notes


def build_graph(deps: WorkerDeps) -> Any:
    settings = deps.settings
    if deps.exam_pool is None:
        raise JobFailedError("EXAM_LANE_NOT_CONFIGURED")
    exam_pool = deps.exam_pool

    async def load_context(state: PaperState) -> dict[str, Any]:
        async with deps.pool.connection() as conn:
            row = await fetch_one(
                conn,
                "select o.faculty_id, c.department_id, c.code, c.title, "
                "v.status::text as sv_status, w.requested_by "
                "from app.course_offerings o join app.courses c on c.id = o.course_id "
                "join app.syllabus_versions v on v.id = %s and v.offering_id = o.id "
                "join ops.workflow_executions w on w.id = %s where o.id = %s",
                (state["syllabus_version_id"], state["execution_id"], state["offering_id"]),
            )
            if row is None:
                raise JobFailedError("CONTEXT_NOT_FOUND")
            if row["sv_status"] != "locked":
                raise JobFailedError("PREREQUISITES_NOT_MET")
            await authorize_requester(
                conn,
                row["requested_by"],
                department_id=row["department_id"],
                faculty_id=row["faculty_id"],
            )
            units = await fetch_all(
                conn,
                "select u.number, u.title, coalesce(string_agg(t.title, '; ' order by "
                "t.position), '') as topics from app.units u left join app.topics t on "
                "t.unit_id = u.id where u.syllabus_version_id = %s group by u.id, u.number, "
                "u.title, u.position order by u.position, u.number",
                (state["syllabus_version_id"],),
            )
            cos = await fetch_all(
                conn,
                "select code, statement from app.course_outcomes where syllabus_version_id = %s "
                "order by position",
                (state["syllabus_version_id"],),
            )
        async with exam_pool.connection() as conn:
            bp = await fetch_one(
                conn, "select spec from exam.blueprints where id = %s", (state["blueprint_id"],)
            )
            if bp is None:
                raise JobFailedError("BLUEPRINT_NOT_FOUND")
            bank = await fetch_all(
                conn,
                "select unit_number, co_code, bloom_level, text from exam.question_bank "
                "where course_code = %s and synthetic order by unit_number, bloom_level",
                (row["code"],),
            )
        spec = BlueprintSpec.model_validate(bp["spec"])
        slots = plan_slots(spec, [c["code"] for c in cos], [u["number"] for u in units])
        return {
            "context": {
                "course_title": f"{row['code']} {row['title']}",
                "requested_by": str(row["requested_by"]) if row["requested_by"] else None,
                "spec": spec.model_dump(mode="json"),
                "units": units,
                "course_outcomes": cos,
                "bank": bank,
                "slots": [vars(sl) for sl in slots],
            },
            "questions": {},
            "redo_slots": [sl.id for sl in slots],
            "round": 0,
        }

    async def draft(state: PaperState) -> dict[str, Any]:
        ctx = state["context"]
        slots = {sl["id"]: sl for sl in ctx["slots"]}
        todo = [slots[i] for i in state.get("redo_slots") or [] if i in slots]
        notes = list(state.get("report", {}).get("repair_notes", [])) if state.get("report") else []
        llm_task = settings.llm_task("question_paper")
        try:
            result = await deps.llm.generate(
                QUESTION_PAPER_SLOTS_V2,
                slot_prompt_inputs(ctx, todo, notes),
                QuestionPaperSlotsV2,
                model=llm_task.model,
                chain=llm_task.chain,
                thinking_level=llm_task.thinking_level,
                workflow_id=UUID(state["execution_id"]),
                node="draft_slots",
                item_key="slots",
                attempt=state.get("round", 0) + 1,
                sealed=True,
                synthetic=state.get("synthetic", True),
            )
        except LlmError as exc:
            raise JobFailedError(exc.code, transient=exc.transient) from None
        questions = apply_slot_texts(ctx, state.get("questions") or {}, todo, result.value)
        log.info(
            "paper.drafted",
            execution_id=state["execution_id"],
            slots=len(todo),
            questions=len(questions),
            round=state.get("round", 0),
        )
        return {"questions": questions}

    async def tag(state: PaperState) -> dict[str, Any]:
        ctx = state["context"]
        questions = dict(state["questions"])
        keys = list(questions)
        if not keys:
            return {}
        llm_task = settings.llm_task("question_tag")
        try:
            result = await deps.llm.generate(
                QUESTION_TAG_V1,
                {
                    "course_outcomes": "\n".join(
                        f"{c['code']}: {c['statement']}" for c in ctx["course_outcomes"]
                    ),
                    "questions": "\n".join(
                        f"[{i}] {questions[k]['text']}" for i, k in enumerate(keys)
                    ),
                },
                QuestionTagV1,
                model=llm_task.model,
                chain=llm_task.chain,
                thinking_level=llm_task.thinking_level,
                workflow_id=UUID(state["execution_id"]),
                node="tag_questions",
                item_key="all",
                attempt=state.get("round", 0) + 1,
                sealed=True,
                synthetic=state.get("synthetic", True),
            )
        except LlmError as exc:
            raise JobFailedError(exc.code, transient=exc.transient) from None
        return {"questions": apply_tags(ctx, questions, result.value)}

    async def validate(state: PaperState) -> dict[str, Any]:
        report, redo, notes = review(state["context"], state["questions"])
        log.info(
            "paper.validated",
            execution_id=state["execution_id"],
            errors=len(report.errors),
            redo=len(redo),
            round=state.get("round", 0),
        )
        data = report.model_dump(mode="json")
        data["repair_notes"] = notes  # in memory only (graph has no checkpointer)
        return {"report": data, "redo_slots": redo}

    def after_validate(state: PaperState) -> str:
        if not state.get("redo_slots") or state.get("round", 0) >= MAX_REPAIR_ROUNDS:
            return "save"
        return "next_round"

    async def next_round(state: PaperState) -> dict[str, Any]:
        return {"round": state.get("round", 0) + 1}

    async def save(state: PaperState) -> dict[str, Any]:
        ordered = sorted(state["questions"].values(), key=lambda q: (q["part"], q["slot"]))
        async with exam_pool.connection() as conn, conn.transaction():
            existing = await fetch_one(
                conn,
                "select id from exam.question_papers where workflow_execution_id = %s",
                (state["execution_id"],),
            )
            if existing is not None:
                return {"paper_id": str(existing["id"]), "outcome": "done"}
            paper = await fetch_one(
                conn,
                "insert into exam.question_papers (offering_id, syllabus_version_id, blueprint_id, "
                "version, synthetic, validation_report, workflow_execution_id, created_by) "
                "select %s, %s, %s, coalesce(max(version), 0) + 1, %s, %s, %s, %s "
                "from exam.question_papers where offering_id = %s returning id",
                (
                    state["offering_id"],
                    state["syllabus_version_id"],
                    state["blueprint_id"],
                    state.get("synthetic", True),
                    Jsonb({k: v for k, v in state["report"].items() if k != "repair_notes"}),
                    state["execution_id"],
                    state["context"].get("requested_by"),
                    state["offering_id"],
                ),
            )
            if paper is None:  # pragma: no cover
                raise JobFailedError("SAVE_FAILED")
            for pos, q in enumerate(ordered):
                await conn.execute(
                    "insert into exam.paper_questions (paper_id, part, slot, position, text, "
                    "marks, "
                    "unit_number, co_code, bloom_level, tagged_bloom, tagged_co) "
                    "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        paper["id"],
                        q["part"],
                        q["slot"],
                        pos,
                        q["text"],
                        q["marks"],
                        q.get("unit_number"),
                        q.get("co_code"),
                        q.get("bloom_level"),
                        q.get("tagged_bloom"),
                        q.get("tagged_co"),
                    ),
                )
        log.info(
            "paper.saved",
            execution_id=state["execution_id"],
            paper_id=str(paper["id"]),
            questions=len(ordered),
            passed=state["report"]["passed"],
        )
        outcome = "done" if state["report"]["passed"] else "needs_attention"
        return {"paper_id": str(paper["id"]), "outcome": outcome}

    g = StateGraph(PaperState)
    g.add_node("load_context", load_context)
    g.add_node("draft", draft)
    g.add_node("tag", tag)
    g.add_node("validate", validate)
    g.add_node("next_round", next_round)
    g.add_node("save", save)
    g.add_edge(START, "load_context")
    g.add_edge("load_context", "draft")
    g.add_edge("draft", "tag")
    g.add_edge("tag", "validate")
    g.add_conditional_edges("validate", after_validate, ["save", "next_round"])
    g.add_edge("next_round", "draft")
    g.add_edge("save", END)
    return g.compile()  # NO checkpointer: question text must not reach ops tables


async def run_question_paper(
    deps: WorkerDeps,
    *,
    execution_id: UUID,
    offering_id: UUID,
    syllabus_version_id: UUID,
    blueprint_id: UUID,
    synthetic: bool,
) -> dict[str, Any]:
    graph = build_graph(deps)
    state = PaperState(
        execution_id=str(execution_id),
        offering_id=str(offering_id),
        syllabus_version_id=str(syllabus_version_id),
        blueprint_id=str(blueprint_id),
        synthetic=synthetic,
    )
    values: dict[str, Any] = await graph.ainvoke(state, {"recursion_limit": 30})
    return values
