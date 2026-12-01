"""Module 3: lecture material from the course's own PDFs (LangGraph).

    retrieve (embed the topic, nearest chunks of THIS offering via pgvector, Python picks k)
    -> draft (one LLM call: notes + slide outline + quiz, citing excerpt keys)
    -> validate (viit_rules.materials: counts, citations, and every quiz answer must be found
       in the passage it cites) -> repair (max 2): only the unsupported quiz questions are
       asked again (lecture_quiz_fix/v1); any other problem redrafts the whole -> save draft

The model only sees excerpts as data between markers and cites them by key ("S1"); the
system maps keys back to chunks, so a citation can never point at something not retrieved.
Checkpoints in ops (thread_id = execution id); a requeued job resumes.
"""

from __future__ import annotations

import re
from typing import Any, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from psycopg.types.json import Jsonb
from viit_core.logging import get_logger
from viit_llm.errors import LlmError
from viit_llm.prompts import LECTURE_MATERIAL_V1, LECTURE_QUIZ_FIX_V1
from viit_rules.materials import MAX_QUIZ, MAX_SECTIONS, MIN_QUIZ, MIN_SECTIONS, check_material
from viit_schemas.llm.lecture_material import LectureMaterialV1, QuizFixV1
from viit_schemas.syllabus import ValidationReport

from viit_worker.deps import WorkerDeps
from viit_worker.jobs import JobFailedError, authorize_requester, busy_hook, fetch_all, fetch_one

log = get_logger("viit_worker.lecture_material")

GRAPH_NAME = "material_generate"
TOP_K = 8
MAX_REPAIR_ROUNDS = 2
EXCERPT_MAX = 1500
_MARKERS = re.compile(r"<{2,}|>{2,}")


class MaterialState(TypedDict, total=False):
    execution_id: str
    offering_id: str
    syllabus_version_id: str
    unit_id: str | None
    topic: str
    context: dict[str, Any]
    sources: list[dict[str, Any]]
    content: dict[str, Any]
    llm_call_id: int
    report: dict[str, Any]
    redo_quiz: list[int]
    notes: list[str]
    round: int
    lecture_material_id: str
    outcome: str


def vector_literal(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in v) + "]"


def excerpts_block(sources: list[dict[str, Any]], texts: dict[str, str]) -> str:
    lines = []
    for s in sources:
        text = _MARKERS.sub(" ", texts[s["key"]])[:EXCERPT_MAX]
        page = f", page {s['page']}" if s.get("page") else ""
        lines.append(f"[{s['key']}] ({s['source_title']}{page})\n{text}")
    return "\n\n".join(lines)


# ---------------------------------------------------------------- pure steps (the eval reuses them)
def source_texts(sources: list[dict[str, Any]]) -> dict[str, str]:
    return {s["key"]: s.get("text") or s.get("excerpt") or "" for s in sources}


def material_inputs(
    ctx: dict[str, Any], topic: str, sources: list[dict[str, Any]], notes: list[str]
) -> dict[str, str]:
    return {
        "course_title": ctx["course_title"],
        "unit": ctx["unit"],
        "topic": topic,
        "course_outcomes": ctx["course_outcomes"] or "(none)",
        "excerpts": excerpts_block(sources, source_texts(sources)),
        "counts": f"{MIN_SECTIONS + 1}-{MAX_SECTIONS // 2} sections; the quiz has "
        f"{MIN_QUIZ}-{min(MAX_QUIZ, 10)} questions.",
        "repair_notes": (
            "\nThe previous draft had these problems; fix them:\n"
            + "\n".join(f"- {m}" for m in notes)
        )
        if notes
        else "",
    }


def quiz_fix_inputs(
    ctx: dict[str, Any],
    topic: str,
    sources: list[dict[str, Any]],
    content: LectureMaterialV1,
    redo: list[int],
    notes: list[str],
) -> dict[str, str]:
    keep = [q.question for n, q in enumerate(content.quiz) if n not in redo]
    return {
        "course_title": ctx["course_title"],
        "topic": topic,
        "excerpts": excerpts_block(sources, source_texts(sources)),
        "count": str(len(redo)),
        "keep": "\n".join(f"- {q}" for q in keep) or "(none)",
        "repair_notes": (
            "\nWhy the old questions were replaced:\n" + "\n".join(f"- {m}" for m in notes)
        )
        if notes
        else "",
    }


def apply_quiz_fix(
    content: LectureMaterialV1, redo: list[int], fix: QuizFixV1
) -> LectureMaterialV1:
    """Replace only the re-asked questions, in order; any not returned stay (and fail again)."""
    quiz = list(content.quiz)
    for n, new in zip(redo, fix.questions, strict=False):
        quiz[n] = new
    return content.model_copy(update={"quiz": quiz})


def review_material(
    content: LectureMaterialV1, sources: list[dict[str, Any]]
) -> tuple[ValidationReport, list[int] | None, list[str]]:
    """(report, quiz questions to re-ask or None for a full redraft, repair notes)."""
    report = check_material(content, [s["key"] for s in sources], source_texts(sources))
    errors = report.errors
    notes = [i.message for i in errors]
    quiz = [i for i in errors if i.path.startswith("quiz[")]
    if errors and len(quiz) == len(errors) and not any(i.code == "QUIZ_COUNT" for i in errors):
        redo = sorted({int(i.path[5 : i.path.index("]")]) for i in quiz})
        return report, redo, notes
    return report, None, notes


def build_graph(deps: WorkerDeps, checkpointer: Any) -> Any:
    settings = deps.settings

    async def retrieve(state: MaterialState) -> dict[str, Any]:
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
            unit = None
            if state.get("unit_id"):
                unit = await fetch_one(
                    conn,
                    "select u.number, u.title, coalesce(string_agg(t.title, '; ' order by "
                    "t.position), '') as topics from app.units u left join app.topics t "
                    "on t.unit_id = u.id where u.id = %s and u.syllabus_version_id = %s "
                    "group by u.id",
                    (state["unit_id"], state["syllabus_version_id"]),
                )
                if unit is None:
                    raise JobFailedError("UNIT_NOT_FOUND")
            cos = await fetch_all(
                conn,
                "select code, statement from app.course_outcomes where syllabus_version_id = %s "
                "order by position",
                (state["syllabus_version_id"],),
            )
            query = " ".join([state["topic"], *([unit["title"], unit["topics"]] if unit else [])])
            try:
                emb = await deps.llm.embed(
                    [query],
                    model=settings.gemini_embedding_model,
                    dim=settings.gemini_embedding_dim,
                    workflow_id=UUID(state["execution_id"]),
                    node="embed_query",
                    task_type="RETRIEVAL_QUERY",
                )
            except LlmError as exc:
                raise JobFailedError(exc.code, transient=exc.transient) from None
            chunks = await fetch_all(
                conn,
                "select c.id, c.page, c.text, s.title as source_title "
                "from app.material_chunks c join app.material_sources s on s.id = c.source_id "
                "where c.offering_id = %s and s.status = 'ready' "
                "order by c.embedding operator(extensions.<=>) %s::extensions.vector "
                "limit %s",
                (state["offering_id"], vector_literal(emb.vectors[0]), TOP_K),
            )
        if not chunks:
            raise JobFailedError("NO_MATERIAL")  # upload course PDFs first
        sources = [
            {
                "key": f"S{n + 1}",
                "chunk_id": c["id"],
                "source_title": c["source_title"],
                "page": c["page"],
                "excerpt": c["text"][:300],
                "text": c["text"],
            }
            for n, c in enumerate(chunks)
        ]
        return {
            "context": {
                "course_title": f"{row['code']} {row['title']}",
                "requested_by": str(row["requested_by"]) if row["requested_by"] else None,
                "unit": f"Unit {unit['number']}: {unit['title']} ({unit['topics']})"
                if unit
                else "(not tied to one unit)",
                "course_outcomes": "\n".join(f"{c['code']}: {c['statement']}" for c in cos),
            },
            "sources": sources,
            "round": 0,
        }

    async def draft(state: MaterialState) -> dict[str, Any]:
        ctx = state["context"]
        sources = state["sources"]
        notes = list(state.get("notes") or [])
        redo = state.get("redo_quiz")
        llm_task = settings.llm_task("notes")
        common: dict[str, Any] = {
            "model": llm_task.model,
            "chain": llm_task.chain,
            "thinking_level": llm_task.thinking_level,
            "workflow_id": UUID(state["execution_id"]),
            "attempt": state.get("round", 0) + 1,
            "on_event": busy_hook(deps, UUID(state["execution_id"])),
        }
        try:
            if redo and state.get("content"):
                content = LectureMaterialV1.model_validate(state["content"])
                fix = await deps.llm.generate(
                    LECTURE_QUIZ_FIX_V1,
                    quiz_fix_inputs(ctx, state["topic"], sources, content, redo, notes),
                    QuizFixV1,
                    node="fix_quiz",
                    item_key=",".join(map(str, redo)),
                    **common,
                )
                fixed = apply_quiz_fix(content, redo, fix.value)
                return {"content": fixed.model_dump(mode="json")}
            result = await deps.llm.generate(
                LECTURE_MATERIAL_V1,
                material_inputs(ctx, state["topic"], sources, notes),
                LectureMaterialV1,
                node="draft_material",
                item_key="all",
                **common,
            )
        except LlmError as exc:
            raise JobFailedError(exc.code, transient=exc.transient) from None
        return {"content": result.value.model_dump(mode="json"), "llm_call_id": result.call_id}

    async def validate(state: MaterialState) -> dict[str, Any]:
        report, redo, notes = review_material(
            LectureMaterialV1.model_validate(state["content"]), state["sources"]
        )
        log.info(
            "material.validated",
            execution_id=state["execution_id"],
            errors=len(report.errors),
            quiz_redo=len(redo or []),
            round=state.get("round", 0),
        )
        return {"report": report.model_dump(mode="json"), "redo_quiz": redo or [], "notes": notes}

    def after_validate(state: MaterialState) -> str:
        if state["report"]["passed"] or state.get("round", 0) >= MAX_REPAIR_ROUNDS:
            return "save"
        return "next_round"

    async def next_round(state: MaterialState) -> dict[str, Any]:
        return {"round": state.get("round", 0) + 1}

    async def save(state: MaterialState) -> dict[str, Any]:
        stored_sources = [
            {k: s[k] for k in ("key", "chunk_id", "source_title", "page", "excerpt", "text")}
            for s in state["sources"]
        ]
        async with deps.pool.connection() as conn, conn.transaction():
            existing = await fetch_one(
                conn,
                "select id from app.lecture_materials where workflow_execution_id = %s",
                (state["execution_id"],),
            )
            if existing is not None:
                material_id = existing["id"]
            else:
                row = await fetch_one(
                    conn,
                    "insert into app.lecture_materials (offering_id, syllabus_version_id, "
                    "unit_id, topic, version, content, sources, validation_report, "
                    "workflow_execution_id, llm_call_id, created_by) "
                    "select %s, %s, %s, %s, coalesce(max(version), 0) + 1, %s, %s, %s, %s, %s, %s "
                    "from app.lecture_materials where offering_id = %s returning id",
                    (
                        state["offering_id"],
                        state["syllabus_version_id"],
                        state.get("unit_id"),
                        state["topic"],
                        Jsonb(state["content"]),
                        Jsonb(stored_sources),
                        Jsonb(state["report"]),
                        state["execution_id"],
                        state.get("llm_call_id"),
                        state["context"].get("requested_by"),
                        state["offering_id"],
                    ),
                )
                if row is None:  # pragma: no cover
                    raise JobFailedError("SAVE_FAILED")
                material_id = row["id"]
        outcome = "done" if state["report"]["passed"] else "needs_attention"
        log.info("material.saved", lecture_material_id=str(material_id), outcome=outcome)
        return {"lecture_material_id": str(material_id), "outcome": outcome}

    g = StateGraph(MaterialState)
    g.add_node("retrieve", retrieve)
    g.add_node("draft", draft)
    g.add_node("validate", validate)
    g.add_node("next_round", next_round)
    g.add_node("save", save)
    g.add_edge(START, "retrieve")
    g.add_edge("retrieve", "draft")
    g.add_edge("draft", "validate")
    g.add_conditional_edges("validate", after_validate, ["save", "next_round"])
    g.add_edge("next_round", "draft")
    g.add_edge("save", END)
    return g.compile(checkpointer=checkpointer)


async def run_lecture_material(
    deps: WorkerDeps,
    checkpointer: Any,
    *,
    execution_id: UUID,
    offering_id: UUID,
    syllabus_version_id: UUID,
    unit_id: UUID | None,
    topic: str,
) -> dict[str, Any]:
    graph = build_graph(deps, checkpointer)
    config = {"configurable": {"thread_id": str(execution_id)}, "recursion_limit": 30}
    snapshot = await graph.aget_state(config)
    if snapshot.next:
        values: dict[str, Any] = await graph.ainvoke(None, config)
    elif snapshot.values.get("outcome"):
        values = dict(snapshot.values)
    else:
        values = await graph.ainvoke(
            MaterialState(
                execution_id=str(execution_id),
                offering_id=str(offering_id),
                syllabus_version_id=str(syllabus_version_id),
                unit_id=str(unit_id) if unit_id else None,
                topic=topic,
            ),
            config,
        )
    return values
