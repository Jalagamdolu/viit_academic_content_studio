"""Lesson plan generation: the first LangGraph workflow.

    load_context -> allocate_sessions -> draft_unit x N (Send, one Gemini call per unit)
      -> collect -> validate -> finalize                    (rules pass)
                             -> plan_repairs -> repair_unit x M -> collect
                                               (failing units only, max 2 rounds)
                             -> needs_attention             (still failing: partial draft + reasons)
                 -> park                                    (a unit's Gemini call failed)

Python owns every number: allocate_sessions fixes dates, session counts and topic
assignment; the model only writes session content (objective, method, activity, CO codes,
references) and cannot change the schedule (its schema has no such fields), and validate
enforces it anyway.

Durability: the Postgres checkpointer (tables in `ops`, created by migration) stores state
after every step and the writes of each finished parallel task. thread_id = the execution
id, so a retried or requeued job resumes from the last checkpoint and finished units are not
drafted again; the LLM reuse cache (workflow, node, unit, attempt) is a second safety net.
State holds plain JSON values only (strict msgpack).

AI failures never cancel sibling units: a unit whose Gemini call fails (daily quota, service
unavailable, ...) records the failure in state instead of raising, so units already in
flight finish and their drafts and llm_calls are kept. Once the quota is known to be used
up, units that have not started yet skip their call. After the join, `park` raises the
failure (the job parks or retries); on resume, only the failed units are sent again.
"""

from __future__ import annotations

import operator
from datetime import date
from typing import Annotated, Any, TypedDict, cast
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from psycopg.types.json import Jsonb
from viit_core.logging import get_logger
from viit_llm.errors import LLM_QUOTA_EXHAUSTED, LLM_SKIPPED, LlmError
from viit_llm.prompts import LESSON_PLAN_UNIT_V1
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
from viit_schemas.syllabus import Severity, ValidationReport

from viit_worker.deps import WorkerDeps
from viit_worker.jobs import (
    PARK_CODES,
    JobFailedError,
    authorize_requester,
    busy_hook,
    fetch_all,
    fetch_one,
)

log = get_logger("viit_worker.lesson_plan")

MAX_REPAIR_ROUNDS = 2
GRAPH_NAME = "lesson_plan_generate"


def merge_dicts(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any]:
    return {**(left or {}), **(right or {})}


class PlanState(TypedDict, total=False):
    execution_id: str
    offering_id: str
    syllabus_version_id: str
    matrix_id: str
    context: dict[str, Any]
    allocation: dict[str, Any]
    drafts: Annotated[dict[str, dict[str, Any]], merge_dicts]  # str(session_no) -> content
    llm_call_ids: Annotated[list[int], operator.add]
    round: int  # 0 = first drafts; 1..MAX_REPAIR_ROUNDS = repair rounds
    report: dict[str, Any]
    repair_units: list[int]
    outcome: str  # "done" | "needs_attention"
    lesson_plan_id: str
    # str(unit_index) -> UnitFailure (None = cleared): units whose Gemini call failed
    failed_units: Annotated[dict[str, Any], merge_dicts]
    retrying: list[dict[str, Any]]  # failures being sent again after a resume


class UnitFailure(TypedDict):
    code: str
    transient: bool
    unit_index: int
    attempt: int
    node: str
    notes: list[str]
    skipped: bool  # True = not called (the quota was already known to be used up)


class UnitTask(TypedDict):
    execution_id: str
    unit_index: int
    attempt: int  # 1 = first draft, 2.. = repairs (LLM reuse-cache key)
    node: str
    notes: list[str]
    context: dict[str, Any]
    sessions: list[dict[str, Any]]


# ---------------------------------------------------------------- helpers
def _units(context: dict[str, Any]) -> list[UnitRef]:
    return [UnitRef.model_validate(u) for u in context["units"]]


def _plan_sessions(state: PlanState) -> list[PlanSession]:
    allocation = Allocation.model_validate(state["allocation"])
    units = _units(state["context"])
    titles = {t.id: t.title for u in units for t in u.topics}
    drafts = state.get("drafts", {})
    out = []
    for a in allocation.sessions:
        d = drafts.get(str(a.session_no), {})
        title = (
            f"Revision: {units[a.unit_index].title}"
            if a.is_buffer
            else "; ".join(titles[t] for t in a.topic_ids)
        )
        out.append(
            PlanSession(
                **a.model_dump(),
                title=title,
                objective=d.get("objective"),
                method=d.get("method"),
                activity=d.get("activity"),
                co_codes=list(d.get("co_codes") or []),
                references=list(d.get("references") or []),
            )
        )
    return out


def _report(state: PlanState) -> ValidationReport:
    ctx = state["context"]
    return validate_lesson_plan(
        Allocation.model_validate(state["allocation"]),
        _plan_sessions(state),
        _units(ctx),
        co_codes=[c["code"] for c in ctx["course_outcomes"]],
        textbooks=ctx["books"],
        methods=ctx["methods"],
    )


def active_failures(state: PlanState) -> list[UnitFailure]:
    failures = [f for f in (state.get("failed_units") or {}).values() if f]
    return sorted(failures, key=lambda f: f["unit_index"])


def _unit_task(
    state: PlanState, unit_index: int, attempt: int, node: str, notes: list[str]
) -> Send:
    sessions = [s for s in state["allocation"]["sessions"] if s["unit_index"] == unit_index]
    return Send(
        node,
        UnitTask(
            execution_id=state["execution_id"],
            unit_index=unit_index,
            attempt=attempt,
            node=node,
            notes=notes,
            context=state["context"],
            sessions=sessions,
        ),
    )


# ---------------------------------------------------------------- the graph
def build_graph(deps: WorkerDeps, checkpointer: Any) -> Any:
    settings = deps.settings
    quota_used_up: set[str] = set()  # execution ids whose run hit the daily quota

    async def load_context(state: PlanState) -> dict[str, Any]:
        async with deps.pool.connection() as conn:
            row = await fetch_one(
                conn,
                "select o.id as offering_id, o.faculty_id, o.calendar_id, c.department_id, "
                "c.title as course_title, c.code as course_code, "
                "v.status::text as syllabus_status, "
                "v.textbooks, v.reference_books, m.status::text as matrix_status, w.requested_by "
                "from app.course_offerings o join app.courses c on c.id = o.course_id "
                "join app.syllabus_versions v on v.id = %s and v.offering_id = o.id "
                "join app.co_po_matrices m on m.id = %s and m.syllabus_version_id = v.id "
                "join ops.workflow_executions w on w.id = %s where o.id = %s",
                (
                    state["syllabus_version_id"],
                    state["matrix_id"],
                    state["execution_id"],
                    state["offering_id"],
                ),
            )
            if row is None:
                raise JobFailedError("CONTEXT_NOT_FOUND")
            if row["syllabus_status"] != "locked" or row["matrix_status"] != "confirmed":
                raise JobFailedError("PREREQUISITES_NOT_MET")
            await authorize_requester(
                conn,
                row["requested_by"],
                department_id=row["department_id"],
                faculty_id=row["faculty_id"],
            )
            units = await fetch_all(
                conn,
                "select id::text, number, title from app.units where syllabus_version_id = %s "
                "order by position, number",
                (state["syllabus_version_id"],),
            )
            topics = await fetch_all(
                conn,
                "select t.id::text, t.unit_id::text, t.title, t.planned_hours::float as hours "
                "from app.topics t join app.units u on u.id = t.unit_id "
                "where u.syllabus_version_id = %s order by u.position, t.position",
                (state["syllabus_version_id"],),
            )
            cos = await fetch_all(
                conn,
                "select code, statement from app.course_outcomes where syllabus_version_id = %s "
                "order by position",
                (state["syllabus_version_id"],),
            )
            if row["calendar_id"] is None:
                raise JobFailedError("NO_CALENDAR")
            cal = await fetch_one(
                conn,
                "select start_date, coalesce(last_instruction_date, end_date) as last_date "
                "from app.academic_calendars where id = %s",
                (row["calendar_id"],),
            )
            days = await fetch_all(
                conn,
                "select date, day_type::text, periods from app.calendar_days "
                "where calendar_id = %s",
                (row["calendar_id"],),
            )
            slots = await fetch_all(
                conn,
                "select weekday, start_period, periods, kind::text "
                "from app.offering_timetable_slots "
                "where offering_id = %s",
                (state["offering_id"],),
            )
        if cal is None:
            raise JobFailedError("NO_CALENDAR")
        unit_refs = [
            UnitRef(
                id=u["id"],
                number=u["number"],
                title=u["title"],
                topics=[
                    TopicRef(id=t["id"], title=t["title"], hours=t["hours"] or 0)
                    for t in topics
                    if t["unit_id"] == u["id"]
                ],
            ).model_dump(mode="json")
            for u in units
        ]
        return {
            "context": {
                "course_title": f"{row['course_code']} {row['course_title']}",
                "units": unit_refs,
                "course_outcomes": cos,
                "books": [*(row["textbooks"] or []), *(row["reference_books"] or [])],
                "methods": list(settings.lesson_methods),
                "calendar": {
                    "start": cal["start_date"].isoformat(),
                    "last_instruction": cal["last_date"].isoformat(),
                    "days": [
                        {
                            "date": d["date"].isoformat(),
                            "day_type": d["day_type"],
                            "periods": d["periods"],
                        }
                        for d in days
                    ],
                    "timetable": slots,
                },
            },
            "round": 0,
        }

    async def allocate_sessions(state: PlanState) -> dict[str, Any]:
        ctx = state["context"]
        cal = ctx["calendar"]
        result = allocate(
            _units(ctx),
            [CalendarDay.model_validate(d) for d in cal["days"]],
            [TimetableSlot.model_validate(s) for s in cal["timetable"]],
            start=date.fromisoformat(cal["start"]),
            last_instruction=date.fromisoformat(cal["last_instruction"]),
        )
        if not result.ok:
            raise JobFailedError("ALLOCATION_FAILED")
        log.info(
            "lesson_plan.allocated",
            execution_id=state["execution_id"],
            sessions=len(result.sessions),
            slots=result.summary.slots_available,
            hours=result.summary.hours_planned,
            buffers=result.summary.buffer_sessions,
            shortfall=result.summary.shortfall_hours,
        )
        return {"allocation": result.model_dump(mode="json")}

    def fan_out_drafts(state: PlanState) -> list[Send]:
        units_with_sessions = sorted({s["unit_index"] for s in state["allocation"]["sessions"]})
        return [_unit_task(state, ui, 1, "draft_unit", []) for ui in units_with_sessions]

    async def write_unit(task: UnitTask) -> dict[str, Any]:
        ctx = task["context"]
        unit = ctx["units"][task["unit_index"]]
        titles = {t["id"]: t["title"] for t in unit["topics"]}
        lines = [
            f"Session {s['session_no']} | {s['date']} | "
            + (
                "Buffer/revision for this unit"
                if s["is_buffer"]
                else "Topic: " + "; ".join(titles.get(t, t) for t in s["topic_ids"])
            )
            for s in task["sessions"]
        ]
        notes = (
            "\nYour previous draft for this unit had these problems. Fix all of them and keep "
            "everything else:\n" + "\n".join(f"- {n}" for n in task["notes"])
            if task["notes"]
            else ""
        )

        def failure(code: str, *, transient: bool, skipped: bool = False) -> dict[str, Any]:
            spec = UnitFailure(
                code=code,
                transient=transient,
                unit_index=task["unit_index"],
                attempt=task["attempt"],
                node=task["node"],
                notes=task["notes"],
                skipped=skipped,
            )
            return {"failed_units": {str(task["unit_index"]): spec}}

        if task["execution_id"] in quota_used_up:  # don't spend requests on an empty quota
            return failure(LLM_QUOTA_EXHAUSTED, transient=False, skipped=True)
        llm_task = settings.llm_task("lesson_plan")
        try:
            result = await deps.llm.generate(
                LESSON_PLAN_UNIT_V1,
                {
                    "course_title": ctx["course_title"],
                    "unit": f"Unit {unit['number']}: {unit['title']}",
                    "sessions": "\n".join(lines),
                    "course_outcomes": "\n".join(
                        f"{c['code']}: {c['statement']}" for c in ctx["course_outcomes"]
                    ),
                    "books": "\n".join(f"- {b}" for b in ctx["books"]) or "(none)",
                    "methods": ", ".join(ctx["methods"]),
                    "repair_notes": notes,
                },
                LessonPlanUnitV1,
                model=llm_task.model,
                fallback_model=llm_task.fallback,
                thinking_level=llm_task.thinking_level,
                workflow_id=UUID(task["execution_id"]),
                node=task["node"],
                item_key=f"unit-{task['unit_index']}",
                attempt=task["attempt"],
                on_event=busy_hook(deps, UUID(task["execution_id"])),
                # units waiting for a request slot don't send once the quota is used up
                go_ahead=lambda: task["execution_id"] not in quota_used_up,
                on_daily_quota=lambda: quota_used_up.add(task["execution_id"]),
            )
        except LlmError as exc:
            if exc.code == LLM_SKIPPED:
                return failure(LLM_QUOTA_EXHAUSTED, transient=False, skipped=True)
            # Never raise here: raising cancels sibling units mid-call (paid, then lost).
            if exc.code in PARK_CODES:
                quota_used_up.add(task["execution_id"])
            log.warning(
                "lesson_plan.unit_failed",
                execution_id=task["execution_id"],
                unit=task["unit_index"],
                error_code=exc.code,
            )
            return failure(exc.code, transient=exc.transient)
        allowed = {s["session_no"] for s in task["sessions"]}
        drafts = {
            str(d.session_no): {
                "objective": d.objective,
                "method": d.method,
                "activity": d.activity,
                "co_codes": d.co_codes,
                "references": d.references,
            }
            for d in result.value.sessions
            if d.session_no in allowed  # anything else is ignored: the schedule is fixed
        }
        return {
            "drafts": drafts,
            "llm_call_ids": [result.call_id],
            "failed_units": {str(task["unit_index"]): None},
        }

    async def collect(state: PlanState) -> dict[str, Any]:
        """Join point after the parallel units (all of them finished or failed)."""
        return {}

    def after_collect(state: PlanState) -> str:
        return "park" if active_failures(state) else "validate"

    async def park(state: PlanState) -> dict[str, Any]:
        """Stop the run with the units' failure; the checkpoint keeps every finished unit."""
        failures = active_failures(state)
        parked = [f for f in failures if f["code"] in PARK_CODES]
        chosen = (parked or failures)[0]
        log.warning(
            "lesson_plan.parked",
            execution_id=state["execution_id"],
            error_code=chosen["code"],
            failed_units=[f["unit_index"] for f in failures],
        )
        raise JobFailedError(chosen["code"], transient=chosen["transient"] and not parked)

    def redispatch(state: PlanState) -> list[Send]:
        """After a resume (run_lesson_plan updates state as `park`): send failed units only."""
        return [
            _unit_task(state, f["unit_index"], f["attempt"], f["node"], f["notes"])
            for f in state.get("retrying") or []
        ]

    async def validate(state: PlanState) -> dict[str, Any]:
        report = _report(state)
        failing = failing_units(report)
        plan_level = [i for i in report.issues if i.severity == Severity.ERROR and i.unit is None]
        if plan_level and not failing:
            failing = sorted({s["unit_index"] for s in state["allocation"]["sessions"]})
        log.info(
            "lesson_plan.validated",
            execution_id=state["execution_id"],
            round=state.get("round", 0),
            errors=len(report.errors),
            failing_units=failing,
        )
        return {"report": report.model_dump(mode="json"), "repair_units": failing}

    def after_validate(state: PlanState) -> str:
        if state["report"]["passed"]:
            return "finalize"
        if state.get("round", 0) < MAX_REPAIR_ROUNDS:
            return "plan_repairs"
        return "needs_attention"

    async def plan_repairs(state: PlanState) -> dict[str, Any]:
        return {"round": state.get("round", 0) + 1}

    def fan_out_repairs(state: PlanState) -> list[Send]:
        report = ValidationReport.model_validate(state["report"])
        plan_level = [i.message for i in report.errors if i.unit is None]
        sends = []
        for ui in state["repair_units"]:
            notes = [i.message for i in report.errors if i.unit == ui] + plan_level
            sends.append(_unit_task(state, ui, state["round"] + 1, "repair_unit", notes))
        return sends

    async def save(state: PlanState, outcome: str) -> dict[str, Any]:
        sessions = _plan_sessions(state)
        async with deps.pool.connection() as conn, conn.transaction():
            existing = await fetch_one(
                conn,
                "select id from app.lesson_plans where workflow_execution_id = %s",
                (state["execution_id"],),
            )
            if existing is not None:
                return {"outcome": outcome, "lesson_plan_id": str(existing["id"])}
            requested = await fetch_one(
                conn,
                "select requested_by from ops.workflow_executions where id = %s",
                (state["execution_id"],),
            )
            plan = await fetch_one(
                conn,
                "insert into app.lesson_plans (offering_id, syllabus_version_id, version, status, "
                "created_by, co_po_matrix_id, allocation, validation_report, "
                "workflow_execution_id) "
                "select %s, %s, coalesce(max(version), 0) + 1, 'draft', %s, %s, %s, %s, %s "
                "from app.lesson_plans where offering_id = %s returning id",
                (
                    state["offering_id"],
                    state["syllabus_version_id"],
                    requested["requested_by"] if requested else None,
                    state["matrix_id"],
                    Jsonb(state["allocation"]),
                    Jsonb(state["report"]),
                    state["execution_id"],
                    state["offering_id"],
                ),
            )
            if plan is None:  # pragma: no cover
                raise JobFailedError("SAVE_FAILED")
            for s in sessions:
                await conn.execute(
                    "insert into app.lesson_sessions (lesson_plan_id, session_no, planned_date, "
                    "period, "
                    "weekday, slot_kind, periods, unit_id, topic_ids, title, objective, method, "
                    "co_codes, activity, book_references, is_buffer) values "
                    "(%s, %s, %s, %s, %s, %s, %s, %s, %s::uuid[], %s, %s, %s, %s, %s, %s, %s)",
                    (
                        plan["id"],
                        s.session_no,
                        s.date,
                        s.start_period,
                        s.weekday,
                        s.kind,
                        s.periods,
                        s.unit_id,
                        s.topic_ids,
                        s.title,
                        s.objective,
                        s.method,
                        s.co_codes,
                        s.activity,
                        s.references,
                        s.is_buffer,
                    ),
                )
        log.info(
            "lesson_plan.saved",
            execution_id=state["execution_id"],
            outcome=outcome,
            lesson_plan_id=str(plan["id"]),
            sessions=len(sessions),
        )
        return {"outcome": outcome, "lesson_plan_id": str(plan["id"])}

    async def finalize(state: PlanState) -> dict[str, Any]:
        return await save(state, "done")

    async def needs_attention(state: PlanState) -> dict[str, Any]:
        return await save(state, "needs_attention")

    g = StateGraph(PlanState)
    g.add_node("load_context", load_context)
    g.add_node("allocate_sessions", allocate_sessions)
    # Send() payloads (UnitTask) differ from the graph state, hence the cast.
    g.add_node("draft_unit", cast(Any, write_unit))
    g.add_node("collect", collect)
    g.add_node("park", park)
    g.add_node("validate", validate)
    g.add_node("plan_repairs", plan_repairs)
    g.add_node("repair_unit", cast(Any, write_unit))
    g.add_node("finalize", finalize)
    g.add_node("needs_attention", needs_attention)
    g.add_edge(START, "load_context")
    g.add_edge("load_context", "allocate_sessions")
    g.add_conditional_edges("allocate_sessions", fan_out_drafts, ["draft_unit"])
    g.add_edge("draft_unit", "collect")
    g.add_conditional_edges("collect", after_collect, ["validate", "park"])
    g.add_conditional_edges("park", redispatch, ["draft_unit", "repair_unit"])
    g.add_conditional_edges(
        "validate", after_validate, ["finalize", "plan_repairs", "needs_attention"]
    )
    g.add_conditional_edges("plan_repairs", fan_out_repairs, ["repair_unit"])
    g.add_edge("repair_unit", "collect")
    g.add_edge("finalize", END)
    g.add_edge("needs_attention", END)
    return g.compile(checkpointer=checkpointer)


async def run_lesson_plan(
    deps: WorkerDeps,
    checkpointer: Any,
    *,
    execution_id: UUID,
    offering_id: UUID,
    syllabus_version_id: UUID,
    matrix_id: UUID,
) -> dict[str, Any]:
    """Run, or resume, the graph for this execution. Returns the final state values."""
    graph = build_graph(deps, checkpointer)
    config = {"configurable": {"thread_id": str(execution_id)}, "recursion_limit": 60}
    snapshot = await graph.aget_state(config)
    if tuple(snapshot.next) == ("park",):
        # Parked after a unit's Gemini call failed: send only the failed units again; every
        # unit that finished is already in the checkpoint and is not called again.
        failures = active_failures(cast(PlanState, snapshot.values))
        log.info(
            "lesson_plan.resuming_failed_units",
            execution_id=str(execution_id),
            units=[f["unit_index"] for f in failures],
        )
        await graph.aupdate_state(
            config,
            {
                "retrying": [dict(f) for f in failures],
                "failed_units": {str(f["unit_index"]): None for f in failures},
            },
            as_node="park",
        )
        values: dict[str, Any] = await graph.ainvoke(None, config)
    elif snapshot.next:
        log.info("lesson_plan.resuming", execution_id=str(execution_id), next=list(snapshot.next))
        values = await graph.ainvoke(None, config)
    elif snapshot.values.get("outcome"):
        values = dict(snapshot.values)  # finished before; nothing to do
    else:
        values = await graph.ainvoke(
            PlanState(
                execution_id=str(execution_id),
                offering_id=str(offering_id),
                syllabus_version_id=str(syllabus_version_id),
                matrix_id=str(matrix_id),
            ),
            config,
        )
    return values
