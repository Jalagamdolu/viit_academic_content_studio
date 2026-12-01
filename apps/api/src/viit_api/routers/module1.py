"""Module 1 core: CO-PO matrix and lesson plans (generate, review, submit, approve).

Every number is computed in Python (viit_rules): CO-PO averages, session allocation, plan
checks. The AI only drafts levels/justifications and session content; faculty edit; the
HoD approves through the existing approval state machine (app.approvals).
"""

from __future__ import annotations

import uuid
from typing import Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, status
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field
from viit_core.db import Conn, fetch_all, fetch_one
from viit_rules.co_po import compute_averages, validate_matrix
from viit_rules.lesson_plan import validate_lesson_plan
from viit_schemas.lesson_plan import (
    Allocation,
    AllocationSummary,
    CoPoCell,
    PlanSession,
    TopicRef,
    UnitRef,
)
from viit_schemas.syllabus import ValidationReport

from viit_api.audit import audit
from viit_api.auth import forbidden
from viit_api.authz import Action, Kind, Resource, authorize, is_allowed
from viit_api.crud import not_found
from viit_api.deps import Ctx

router = APIRouter(tags=["module1"])
MatrixStatus = Literal["none", "draft", "confirmed"]


def conflict(message: str, code: str = "CONFLICT") -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, {"code": code, "message": message})


def unprocessable(message: str, code: str, **extra: Any) -> HTTPException:
    return HTTPException(
        status.HTTP_422_UNPROCESSABLE_CONTENT, {"code": code, "message": message, **extra}
    )


async def use_job_queue(ctx: Ctx, request: Request) -> None:
    """Approvals queue render/deliver jobs in the database (trigger on app.approvals);
    tell it which Procrastinate queue this API uses (tests use their own)."""
    await ctx.conn.execute(
        "select set_config('app.job_queue', %s, true)", (request.app.state.settings.job_queue,)
    )


async def _enqueue(
    ctx: Ctx,
    request: Request,
    *,
    task: str,
    offering_id: UUID,
    args: dict[str, str],
    lock: str,
    key: str,
) -> dict[str, Any]:
    job = await fetch_one(
        ctx.conn,
        "select execution_id, job_id, created from app.enqueue_job(%s, %s, %s, %s, %s, %s)",
        (task, offering_id, Jsonb(args), lock, key[:200], request.app.state.settings.job_queue),
    )
    if job is None:  # pragma: no cover
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "could not queue the job")
    return job


class JobAccepted(BaseModel):
    job_id: UUID
    created: bool


# =================================================================== CO-PO
class CoPoOutcome(BaseModel):
    code: str
    statement: str
    kind: Literal["po", "pso"]


class CoPoMatrixOut(BaseModel):
    id: UUID | None
    syllabus_version_id: UUID
    status: Literal["none", "draft", "confirmed"]
    course_outcomes: list[dict[str, str]]
    outcomes: list[CoPoOutcome]
    cells: list[CoPoCell]
    averages: dict[str, float | None]  # stored on confirm; a live preview while draft
    averaging_method: str
    validation_report: ValidationReport | None
    job_id: UUID | None
    can_edit: bool
    can_suggest: bool
    can_confirm: bool


async def _syllabus(ctx: Ctx, version_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        ctx.conn,
        "select v.id, v.status::text as status, v.offering_id, v.created_by, v.edited_by, "
        "o.faculty_id, c.department_id, c.program_id, c.title as course_title "
        "from app.syllabus_versions v join app.course_offerings o on o.id = v.offering_id "
        "join app.courses c on c.id = o.course_id where v.id = %s",
        (version_id,),
    )
    if row is None:
        raise not_found()
    return row


def _content(row: dict[str, Any], **kw: Any) -> Resource:
    return Resource(
        Kind.COURSE_CONTENT, department_id=row["department_id"], owner_id=row["faculty_id"], **kw
    )


async def _matrix_view(ctx: Ctx, sv: dict[str, Any], method: str) -> CoPoMatrixOut:
    m = await fetch_one(
        ctx.conn,
        "select id, status::text as status, averages, averaging_method, workflow_execution_id "
        "from app.co_po_matrices where syllabus_version_id = %s",
        (sv["id"],),
    )
    cos = await fetch_all(
        ctx.conn,
        "select code, statement from app.course_outcomes where syllabus_version_id = %s order by "
        "position",
        (sv["id"],),
    )
    outcomes = await fetch_all(
        ctx.conn,
        "select code, statement, 'po' as kind from app.program_outcomes where program_id = %s "
        "union all select code, statement, 'pso' from app.pso where program_id = %s order by "
        "kind, code",
        (sv["program_id"], sv["program_id"]),
    )
    rows = await fetch_all(
        ctx.conn,
        "select co.code as co_code, coalesce(po.code, ps.code) as outcome_code, m.level, "
        "m.justification, m.set_by::text as set_by from app.co_po_mappings m "
        "join app.course_outcomes co on co.id = m.course_outcome_id "
        "left join app.program_outcomes po on po.id = m.program_outcome_id "
        "left join app.pso ps on ps.id = m.pso_id where co.syllabus_version_id = %s",
        (sv["id"],),
    )
    cells = [CoPoCell.model_validate(r) for r in rows]
    codes = [o["code"] for o in outcomes]
    report = validate_matrix(cells, [c["code"] for c in cos], codes) if m else None
    status_ = m["status"] if m else "none"
    averages = (
        m["averages"]
        if m and m["status"] == "confirmed"
        else compute_averages(cells, codes, method=(m or {}).get("averaging_method") or method)
    )
    owner = sv["status"] == "locked" and is_allowed(ctx.user, Action.UPDATE, _content(sv))
    return CoPoMatrixOut(
        id=m["id"] if m else None,
        syllabus_version_id=sv["id"],
        status=cast(MatrixStatus, status_),
        course_outcomes=cos,
        outcomes=[CoPoOutcome.model_validate(o) for o in outcomes],
        cells=cells,
        averages=averages,
        averaging_method=(m or {}).get("averaging_method") or method,
        validation_report=report,
        job_id=m["workflow_execution_id"] if m else None,
        can_edit=owner and status_ == "draft",
        can_suggest=owner and status_ != "confirmed" and not (m and m["workflow_execution_id"]),
        can_confirm=owner and status_ == "draft" and bool(report and report.passed),
    )


@router.get("/syllabus-versions/{version_id}/co-po", response_model=CoPoMatrixOut)
async def get_co_po(version_id: UUID, request: Request, ctx: Ctx) -> CoPoMatrixOut:
    sv = await _syllabus(ctx, version_id)
    authorize(ctx.user, Action.READ, _content(sv, state=sv["status"]))
    return await _matrix_view(ctx, sv, request.app.state.settings.co_po_averaging_method)


async def _ensure_matrix(ctx: Ctx, sv: dict[str, Any], method: str) -> dict[str, Any]:
    if sv["status"] != "locked":
        raise conflict("Confirm and lock the syllabus first.", "SYLLABUS_NOT_LOCKED")
    m = await fetch_one(
        ctx.conn,
        "select id, status::text as status, workflow_execution_id from app.co_po_matrices "
        "where syllabus_version_id = %s",
        (sv["id"],),
    )
    if m is None:
        m = await fetch_one(
            ctx.conn,
            "insert into app.co_po_matrices (offering_id, syllabus_version_id, created_by, "
            "averaging_method) "
            "values (%s, %s, %s, %s) returning id, status::text as status, workflow_execution_id",
            (sv["offering_id"], sv["id"], ctx.user.id, method),
        )
        if m is None:  # pragma: no cover
            raise HTTPException(
                status.HTTP_500_INTERNAL_SERVER_ERROR, "could not create the matrix"
            )
        await audit(
            ctx,
            "co_po.create",
            entity_type="co_po_matrix",
            entity_id=m["id"],
            department_id=sv["department_id"],
        )
    return m


@router.post(
    "/syllabus-versions/{version_id}/co-po/suggest",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def suggest_co_po(version_id: UUID, request: Request, ctx: Ctx) -> JobAccepted:
    sv = await _syllabus(ctx, version_id)
    authorize(ctx.user, Action.CREATE, _content(sv))
    m = await _ensure_matrix(ctx, sv, request.app.state.settings.co_po_averaging_method)
    if m["status"] != "draft":
        raise conflict("This CO-PO matrix is already confirmed.", "MATRIX_CONFIRMED")
    job = await _enqueue(
        ctx,
        request,
        task="viit:co_po_suggest",
        offering_id=sv["offering_id"],
        args={"matrix_id": str(m["id"])},
        lock=f"co_po:{m['id']}",
        key=f"co_po_suggest:{m['id']}",
    )
    await ctx.conn.execute(
        "update app.co_po_matrices set workflow_execution_id = %s where id = %s and "
        "workflow_execution_id is null",
        (job["execution_id"], m["id"]),
    )
    await audit(
        ctx,
        "co_po.suggest_requested",
        entity_type="co_po_matrix",
        entity_id=m["id"],
        department_id=sv["department_id"],
        details={"job_id": str(job["execution_id"])},
    )
    return JobAccepted(job_id=job["execution_id"], created=job["created"])


class CellIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    co_code: str = Field(max_length=20)
    outcome_code: str = Field(max_length=20)
    level: int = Field(ge=0, le=3)


class CellsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cells: list[CellIn] = Field(max_length=2000)


async def _matrix_and_syllabus(ctx: Ctx, matrix_id: UUID) -> tuple[dict[str, Any], dict[str, Any]]:
    m = await fetch_one(
        ctx.conn,
        "select id, status::text as status, syllabus_version_id from app.co_po_matrices where id "
        "= %s",
        (matrix_id,),
    )
    if m is None:
        raise not_found()
    return m, await _syllabus(ctx, m["syllabus_version_id"])


@router.put("/co-po-matrices/{matrix_id}/cells", response_model=CoPoMatrixOut)
async def save_cells(matrix_id: UUID, body: CellsIn, request: Request, ctx: Ctx) -> CoPoMatrixOut:
    m, sv = await _matrix_and_syllabus(ctx, matrix_id)
    authorize(ctx.user, Action.UPDATE, _content(sv))
    if m["status"] != "draft":
        raise conflict("This CO-PO matrix is confirmed.", "MATRIX_CONFIRMED")
    changed = 0
    for cell in body.cells:
        co = await fetch_one(
            ctx.conn,
            "select id from app.course_outcomes where syllabus_version_id = %s and code = %s",
            (sv["id"], cell.co_code),
        )
        po = await fetch_one(
            ctx.conn,
            "select id, 'po' as kind from app.program_outcomes where program_id = %s and code = %s "
            "union all select id, 'pso' from app.pso where program_id = %s and code = %s",
            (sv["program_id"], cell.outcome_code, sv["program_id"], cell.outcome_code),
        )
        if co is None or po is None:
            raise unprocessable(
                f"Unknown cell {cell.co_code} x {cell.outcome_code}.", "UNKNOWN_CELL"
            )
        po_id, pso_id = (po["id"], None) if po["kind"] == "po" else (None, po["id"])
        cur = await ctx.conn.execute(
            "insert into app.co_po_mappings (course_outcome_id, program_outcome_id, pso_id, "
            "level, set_by) "
            "values (%s, %s, %s, %s, 'faculty') on conflict on constraint co_po_mappings_key do "
            "update "
            "set level = excluded.level, set_by = 'faculty' "
            "where app.co_po_mappings.level is distinct from excluded.level",
            (co["id"], po_id, pso_id, cell.level),
        )
        changed += cur.rowcount
    if changed:
        await audit(
            ctx,
            "co_po.edit",
            entity_type="co_po_matrix",
            entity_id=matrix_id,
            department_id=sv["department_id"],
            details={"cells_changed": changed},
        )
    return await _matrix_view(ctx, sv, request.app.state.settings.co_po_averaging_method)


@router.post("/co-po-matrices/{matrix_id}/confirm", response_model=CoPoMatrixOut)
async def confirm_matrix(matrix_id: UUID, request: Request, ctx: Ctx) -> CoPoMatrixOut:
    m, sv = await _matrix_and_syllabus(ctx, matrix_id)
    authorize(ctx.user, Action.CONFIRM, _content(sv))
    if m["status"] != "draft":
        raise conflict("This CO-PO matrix is already confirmed.", "MATRIX_CONFIRMED")
    view = await _matrix_view(ctx, sv, request.app.state.settings.co_po_averaging_method)
    if view.validation_report is None or not view.validation_report.passed:
        raise unprocessable(
            "Give every CO a level for every PO/PSO (0 = no link).",
            "VALIDATION_FAILED",
            report=view.validation_report.model_dump(mode="json")
            if view.validation_report
            else None,
        )
    averages = compute_averages(
        view.cells, [o.code for o in view.outcomes], method=view.averaging_method
    )
    await ctx.conn.execute(
        "update app.co_po_matrices set status = 'confirmed', averages = %s, confirmed_at = now(), "
        "confirmed_by = %s where id = %s",
        (Jsonb(averages), ctx.user.id, matrix_id),
    )
    await audit(
        ctx,
        "co_po.confirm",
        entity_type="co_po_matrix",
        entity_id=matrix_id,
        department_id=sv["department_id"],
        details={
            "method": view.averaging_method,
            "ai_cells_kept": sum(1 for c in view.cells if c.set_by == "ai"),
            "faculty_cells": sum(1 for c in view.cells if c.set_by == "faculty"),
        },
    )
    return await _matrix_view(ctx, sv, request.app.state.settings.co_po_averaging_method)


# =================================================================== lesson plans
class GenerateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    syllabus_version_id: UUID


@router.post(
    "/offerings/{offering_id}/lesson-plans/generate",
    response_model=JobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def generate_plan(
    offering_id: UUID,
    body: GenerateIn,
    request: Request,
    ctx: Ctx,
    idempotency_key: str | None = Header(default=None),
) -> JobAccepted:
    sv = await _syllabus(ctx, body.syllabus_version_id)
    if sv["offering_id"] != offering_id:
        raise not_found()
    authorize(ctx.user, Action.CREATE, _content(sv))
    m = await fetch_one(
        ctx.conn,
        "select id, status::text as status from app.co_po_matrices where syllabus_version_id = %s",
        (sv["id"],),
    )
    if sv["status"] != "locked" or m is None or m["status"] != "confirmed":
        raise conflict(
            "Lock the syllabus and confirm its CO-PO matrix first.", "PREREQUISITES_NOT_MET"
        )
    job = await _enqueue(
        ctx,
        request,
        task="viit:lesson_plan_generate",
        offering_id=offering_id,
        args={
            "offering_id": str(offering_id),
            "syllabus_version_id": str(sv["id"]),
            "matrix_id": str(m["id"]),
        },
        # one active generation per offering + syllabus version
        lock=f"lesson_plan:{offering_id}:{sv['id']}",
        key=idempotency_key or f"lesson_plan:{sv['id']}:{uuid.uuid4()}",
    )
    await audit(
        ctx,
        "lesson_plan.generate_requested",
        entity_type="workflow_execution",
        entity_id=job["execution_id"],
        department_id=sv["department_id"],
        details={"syllabus_version_id": str(sv["id"]), "matrix_id": str(m["id"])},
    )
    return JobAccepted(job_id=job["execution_id"], created=job["created"])


class PlanSummary(BaseModel):
    id: UUID
    version: int
    status: str
    sessions: int
    errors: int
    created_at: str


class ReadinessOut(BaseModel):
    syllabus_version_id: UUID | None
    syllabus_status: str | None
    matrix_status: str
    can_generate: bool
    plans: list[PlanSummary]


@router.get("/offerings/{offering_id}/lesson-plans", response_model=ReadinessOut)
async def list_plans(offering_id: UUID, ctx: Ctx) -> ReadinessOut:
    o = await fetch_one(
        ctx.conn,
        "select o.id, o.faculty_id, c.department_id from app.course_offerings o "
        "join app.courses c on c.id = o.course_id where o.id = %s",
        (offering_id,),
    )
    if o is None:
        raise not_found()
    sv = await fetch_one(
        ctx.conn,
        "select v.id, v.status::text as status, coalesce(m.status::text, 'none') as matrix_status "
        "from app.syllabus_versions v left join app.co_po_matrices m on m.syllabus_version_id = "
        "v.id "
        "where v.offering_id = %s order by (v.status = 'locked') desc, v.version desc limit 1",
        (offering_id,),
    )
    rows = await fetch_all(
        ctx.conn,
        "select p.id, p.version, p.status::text as status, p.validation_report, p.created_at, "
        "(select count(*) from app.lesson_sessions s where s.lesson_plan_id = p.id) as sessions "
        "from app.lesson_plans p where p.offering_id = %s order by p.version desc",
        (offering_id,),
    )
    plans = [
        PlanSummary(
            id=r["id"],
            version=r["version"],
            status=r["status"],
            sessions=r["sessions"],
            errors=sum(
                1
                for i in (r["validation_report"] or {}).get("issues", [])
                if i.get("severity") == "error"
            ),
            created_at=r["created_at"].isoformat(),
        )
        for r in rows
        if is_allowed(
            ctx.user,
            Action.READ,
            Resource(
                Kind.COURSE_CONTENT,
                department_id=o["department_id"],
                owner_id=o["faculty_id"],
                state=r["status"],
            ),
        )
    ]
    if rows and not plans:
        raise forbidden()
    ready = bool(sv and sv["status"] == "locked" and sv["matrix_status"] == "confirmed")
    return ReadinessOut(
        syllabus_version_id=sv["id"] if sv else None,
        syllabus_status=sv["status"] if sv else None,
        matrix_status=sv["matrix_status"] if sv else "none",
        can_generate=ready
        and is_allowed(
            ctx.user,
            Action.CREATE,
            Resource(
                Kind.COURSE_CONTENT, department_id=o["department_id"], owner_id=o["faculty_id"]
            ),
        ),
        plans=plans,
    )


class SessionOut(PlanSession):
    id: UUID
    unit_title: str
    topic_titles: list[str]


class ApprovalOut(BaseModel):
    from_state: str
    to_state: str
    actor_name: str | None
    comment: str | None
    created_at: str


class DraftModel(BaseModel):
    model: str
    calls: int


class LessonPlanOut(BaseModel):
    id: UUID
    offering_id: UUID
    version: int
    status: str
    allocation: AllocationSummary | None
    allocation_issues: list[dict[str, Any]]
    sessions: list[SessionOut]
    validation_report: ValidationReport | None
    approvals: list[ApprovalOut]
    drafted_by: list[DraftModel] = []  # which model(s) wrote the AI draft (ops.llm_calls)
    methods: list[str]
    course_outcomes: list[dict[str, str]]
    books: list[str]
    can_edit: bool
    can_submit: bool
    can_review: bool  # approve / request changes
    can_release: bool = False  # approved -> released (Drive delivery + alert)


async def _plan(ctx: Ctx, plan_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        ctx.conn,
        "select p.*, p.status::text as status_text, o.faculty_id, c.department_id, "
        "v.textbooks, v.reference_books from app.lesson_plans p "
        "join app.course_offerings o on o.id = p.offering_id join app.courses c on c.id = "
        "o.course_id "
        "join app.syllabus_versions v on v.id = p.syllabus_version_id where p.id = %s",
        (plan_id,),
    )
    if row is None:
        raise not_found()
    last = await fetch_one(
        ctx.conn,
        "select actor_id from app.approvals where entity_type = 'lesson_plan' and entity_id = %s "
        "and to_state = 'submitted' order by created_at desc limit 1",
        (plan_id,),
    )
    row["submitted_by"] = last["actor_id"] if last else None
    return row


def _plan_resource(p: dict[str, Any]) -> Resource:
    return Resource(
        Kind.COURSE_CONTENT,
        id=p["id"],
        department_id=p["department_id"],
        owner_id=p["faculty_id"],
        created_by=p["created_by"],
        submitted_by=p["submitted_by"],
        edited_by=frozenset(p["edited_by"] or []),
        state=p["status_text"],
    )


async def _units(conn: Conn, syllabus_version_id: UUID) -> list[UnitRef]:
    units = await fetch_all(
        conn,
        "select id::text, number, title from app.units where syllabus_version_id = %s "
        "order by position, number",
        (syllabus_version_id,),
    )
    topics = await fetch_all(
        conn,
        "select t.id::text, t.unit_id::text, t.title, t.planned_hours::float as hours from "
        "app.topics t "
        "join app.units u on u.id = t.unit_id where u.syllabus_version_id = %s order by "
        "u.position, t.position",
        (syllabus_version_id,),
    )
    return [
        UnitRef(
            id=u["id"],
            number=u["number"],
            title=u["title"],
            topics=[
                TopicRef(id=t["id"], title=t["title"], hours=t["hours"] or 0)
                for t in topics
                if t["unit_id"] == u["id"]
            ],
        )
        for u in units
    ]


async def _sessions(conn: Conn, plan_id: UUID, units: list[UnitRef]) -> list[SessionOut]:
    rows = await fetch_all(
        conn,
        "select id, session_no, planned_date, weekday, period, periods, slot_kind::text, "
        "unit_id::text, "
        "topic_ids::text[] as topic_ids, title, objective, method, activity, co_codes, "
        "book_references, "
        "is_buffer from app.lesson_sessions where lesson_plan_id = %s order by session_no",
        (plan_id,),
    )
    index = {u.id: i for i, u in enumerate(units)}
    titles = {t.id: t.title for u in units for t in u.topics}
    return [
        SessionOut(
            id=r["id"],
            session_no=r["session_no"],
            date=r["planned_date"],
            weekday=r["weekday"] or 0,
            start_period=r["period"] or 0,
            periods=r["periods"],
            kind=r["slot_kind"],
            unit_index=index.get(r["unit_id"], -1),
            unit_id=r["unit_id"] or "",
            topic_ids=list(r["topic_ids"] or []),
            is_buffer=r["is_buffer"],
            title=r["title"],
            objective=r["objective"],
            method=r["method"],
            activity=r["activity"],
            co_codes=list(r["co_codes"] or []),
            references=list(r["book_references"] or []),
            unit_title=units[index[r["unit_id"]]].title if r["unit_id"] in index else "",
            topic_titles=[titles.get(t, "") for t in (r["topic_ids"] or [])],
        )
        for r in rows
    ]


async def _check_plan(
    ctx: Ctx, request: Request, p: dict[str, Any]
) -> tuple[ValidationReport, list[SessionOut]]:
    units = await _units(ctx.conn, p["syllabus_version_id"])
    sessions = await _sessions(ctx.conn, p["id"], units)
    cos = await fetch_all(
        ctx.conn,
        "select code from app.course_outcomes where syllabus_version_id = %s",
        (p["syllabus_version_id"],),
    )
    if p["allocation"] is None:
        raise conflict("This plan has no allocation (created before Phase 4).", "NO_ALLOCATION")
    report = validate_lesson_plan(
        Allocation.model_validate(p["allocation"]),
        [PlanSession.model_validate(s.model_dump()) for s in sessions],
        units,
        co_codes=[c["code"] for c in cos],
        textbooks=[*(p["textbooks"] or []), *(p["reference_books"] or [])],
        methods=list(request.app.state.settings.lesson_methods),
    )
    return report, sessions


async def _plan_out(ctx: Ctx, request: Request, plan_id: UUID) -> LessonPlanOut:
    p = await _plan(ctx, plan_id)
    drafted_by = await fetch_all(
        ctx.conn, "select model, calls from app.lesson_plan_draft_models(%s)", (plan_id,)
    )
    units = await _units(ctx.conn, p["syllabus_version_id"])
    sessions = await _sessions(ctx.conn, plan_id, units)
    cos = await fetch_all(
        ctx.conn,
        "select code, statement from app.course_outcomes "
        "where syllabus_version_id = %s order by position",
        (p["syllabus_version_id"],),
    )
    approvals = await fetch_all(
        ctx.conn,
        "select a.from_state::text, a.to_state::text, "
        "coalesce(a.actor_name, pr.full_name) as actor_name, a.comment, "
        "a.created_at "
        "from app.approvals a left join app.profiles pr on pr.id = a.actor_id "
        "where a.entity_type = 'lesson_plan' and a.entity_id = %s order by a.created_at",
        (plan_id,),
    )
    resource = _plan_resource(p)
    alloc = Allocation.model_validate(p["allocation"]) if p["allocation"] else None
    report = (
        ValidationReport.model_validate(p["validation_report"]) if p["validation_report"] else None
    )
    editable = p["status_text"] in ("draft", "changes_requested")
    return LessonPlanOut(
        id=p["id"],
        offering_id=p["offering_id"],
        version=p["version"],
        status=p["status_text"],
        allocation=alloc.summary if alloc else None,
        allocation_issues=[i.model_dump() for i in alloc.issues] if alloc else [],
        sessions=sessions,
        validation_report=report,
        approvals=[
            ApprovalOut(**{**a, "created_at": a["created_at"].isoformat()}) for a in approvals
        ],
        drafted_by=[DraftModel.model_validate(d) for d in drafted_by],
        methods=list(request.app.state.settings.lesson_methods),
        course_outcomes=cos,
        books=[*(p["textbooks"] or []), *(p["reference_books"] or [])],
        can_edit=editable and is_allowed(ctx.user, Action.UPDATE, resource),
        can_submit=editable
        and bool(report and report.passed)
        and is_allowed(ctx.user, Action.SUBMIT, resource),
        can_review=p["status_text"] == "submitted"
        and is_allowed(ctx.user, Action.APPROVE, resource),
        can_release=p["status_text"] == "approved"
        and is_allowed(ctx.user, Action.RELEASE, resource),
    )


@router.get("/lesson-plans/{plan_id}", response_model=LessonPlanOut)
async def get_plan(plan_id: UUID, request: Request, ctx: Ctx) -> LessonPlanOut:
    p = await _plan(ctx, plan_id)
    authorize(ctx.user, Action.READ, _plan_resource(p))
    return await _plan_out(ctx, request, plan_id)


class SessionEdit(BaseModel):
    """Content only: dates, slots, units and topics come from the allocation."""

    model_config = ConfigDict(extra="forbid")
    session_no: int
    objective: str | None = Field(default=None, max_length=1000)
    method: str | None = Field(default=None, max_length=100)
    activity: str | None = Field(default=None, max_length=1000)
    co_codes: list[str] = Field(default_factory=list, max_length=20)
    references: list[str] = Field(default_factory=list, max_length=10)


class SessionsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sessions: list[SessionEdit] = Field(max_length=500)


@router.put("/lesson-plans/{plan_id}/sessions", response_model=LessonPlanOut)
async def save_sessions(
    plan_id: UUID, body: SessionsIn, request: Request, ctx: Ctx
) -> LessonPlanOut:
    p = await _plan(ctx, plan_id)
    authorize(ctx.user, Action.UPDATE, _plan_resource(p))
    if p["status_text"] not in ("draft", "changes_requested"):
        raise conflict(
            "Only a draft (or a plan sent back for changes) can be edited.", "NOT_EDITABLE"
        )
    changed = 0
    for s in body.sessions:
        cur = await ctx.conn.execute(
            "update app.lesson_sessions set objective = %s, method = %s, activity = %s, co_codes "
            "= %s, "
            "book_references = %s where lesson_plan_id = %s and session_no = %s",
            (s.objective, s.method, s.activity, s.co_codes, s.references, plan_id, s.session_no),
        )
        if cur.rowcount == 0:
            raise unprocessable(
                f"Session {s.session_no} is not part of this plan.", "UNKNOWN_SESSION"
            )
        changed += 1
    report, _ = await _check_plan(ctx, request, p)
    await ctx.conn.execute(
        "update app.lesson_plans set validation_report = %s where id = %s",
        (Jsonb(report.model_dump(mode="json")), plan_id),
    )
    await audit(
        ctx,
        "lesson_plan.edit",
        entity_type="lesson_plan",
        entity_id=plan_id,
        department_id=p["department_id"],
        details={"sessions": changed, "errors": len(report.errors)},
    )
    return await _plan_out(ctx, request, plan_id)


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    comment: str | None = Field(default=None, max_length=2000)


async def _transition(
    ctx: Ctx,
    request: Request,
    plan_id: UUID,
    action: Action,
    to_state: str,
    comment: str | None,
) -> LessonPlanOut:
    p = await _plan(ctx, plan_id)
    authorize(ctx.user, action, _plan_resource(p))
    if action == Action.SUBMIT:
        if p["status_text"] not in ("draft", "changes_requested"):
            raise conflict("Only a draft can be submitted.", "NOT_SUBMITTABLE")
        report, _ = await _check_plan(ctx, request, p)
        await ctx.conn.execute(
            "update app.lesson_plans set validation_report = %s where id = %s",
            (Jsonb(report.model_dump(mode="json")), plan_id),
        )
        if not report.passed:
            raise unprocessable(
                "Fix the errors before submitting.",
                "VALIDATION_FAILED",
                report=report.model_dump(mode="json"),
            )
    elif action == Action.RELEASE:
        if p["status_text"] != "approved":
            raise conflict("Only an approved plan can be released.", "NOT_APPROVED")
    elif p["status_text"] != "submitted":
        raise conflict("Only a submitted plan can be reviewed.", "NOT_SUBMITTED")
    await use_job_queue(ctx, request)
    await ctx.conn.execute(
        "insert into app.approvals (offering_id, entity_type, entity_id, entity_version, "
        "from_state, "
        "to_state, actor_id, comment) values (%s, 'lesson_plan', %s, %s, %s, %s, %s, %s)",
        (p["offering_id"], plan_id, p["version"], p["status_text"], to_state, ctx.user.id, comment),
    )
    await audit(
        ctx,
        f"lesson_plan.{action.value}",
        entity_type="lesson_plan",
        entity_id=plan_id,
        department_id=p["department_id"],
        details={"from": p["status_text"], "to": to_state, "has_comment": bool(comment)},
    )
    return await _plan_out(ctx, request, plan_id)


@router.post("/lesson-plans/{plan_id}/submit", response_model=LessonPlanOut)
async def submit_plan(
    plan_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> LessonPlanOut:
    return await _transition(
        ctx, request, plan_id, Action.SUBMIT, "submitted", (body or ReviewIn()).comment
    )


@router.post("/lesson-plans/{plan_id}/approve", response_model=LessonPlanOut)
async def approve_plan(
    plan_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> LessonPlanOut:
    return await _transition(
        ctx, request, plan_id, Action.APPROVE, "approved", (body or ReviewIn()).comment
    )


@router.post("/lesson-plans/{plan_id}/request-changes", response_model=LessonPlanOut)
async def request_changes(
    plan_id: UUID, body: ReviewIn, request: Request, ctx: Ctx
) -> LessonPlanOut:
    if not (body.comment or "").strip():
        raise unprocessable("Say what should change.", "COMMENT_REQUIRED")
    return await _transition(
        ctx, request, plan_id, Action.REQUEST_CHANGES, "changes_requested", body.comment
    )


@router.post("/lesson-plans/{plan_id}/release", response_model=LessonPlanOut)
async def release_plan(
    plan_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> LessonPlanOut:
    """HoD releases an approved plan: queues delivery to Drive and the email alert."""
    return await _transition(
        ctx, request, plan_id, Action.RELEASE, "released", (body or ReviewIn()).comment
    )
