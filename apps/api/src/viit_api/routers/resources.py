"""Module 4: course resource lists (draft by the worker, faculty review, HoD approval).

- POST /syllabus-versions/{id}/resources/generate: queue the curate job (owner, locked syllabus).
- GET  /syllabus-versions/{id}/resources, GET /resource-lists/{id}: the latest list + live rules.
- PUT  /resource-lists/{id}/items: include/exclude, confirm titles, retag (draft only).
- POST /resource-lists/{id}/items: add a URL (checked by the worker's SSRF-guarded checker).
- POST /resource-lists/{id}/recheck: manual link re-check (no scheduled re-check).
- POST /resource-lists/{id}/submit | approve | request-changes | release (same SoD as Module 1).
The API never fetches a URL itself. IQAC reads approved/released lists.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Request, status
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field
from viit_core.db import fetch_all, fetch_one
from viit_rules.resources import ListItem, ResourceRules, check_list
from viit_schemas.resources import LinkStatus, ResourceType
from viit_schemas.syllabus import ValidationReport

from viit_api.audit import audit
from viit_api.authz import Action, Kind, Resource, authorize, is_allowed
from viit_api.crud import not_found
from viit_api.deps import Ctx
from viit_api.routers.module1 import (
    ReviewIn,
    _enqueue,
    conflict,
    unprocessable,
    use_job_queue,
)

router = APIRouter(tags=["resources"])

TypeName = Literal["video", "book", "notes", "article", "paper", "course"]


class UnitOut(BaseModel):
    index: int
    id: UUID
    number: int
    title: str


class ItemOut(BaseModel):
    id: UUID
    unit_id: UUID | None
    unit_index: int | None
    position: int
    source: str
    url: str
    type: str
    title: str  # confirmed title, else the provider's (display only)
    confirmed_title: str | None
    author: str | None
    duration_s: int | None
    co_codes: list[str]
    link_status: str
    link_reason: str | None
    checked_at: datetime | None
    ai_score: float | None
    ai_reason: str | None  # plain text from the model; the UI renders it as text (escaped)
    added_by: str
    removed: bool


class ApprovalOut(BaseModel):
    to_state: str
    actor_name: str | None
    comment: str | None
    created_at: datetime


class ResourceListOut(BaseModel):
    id: UUID
    version: int
    status: str
    syllabus_version_id: UUID
    offering_id: UUID
    units: list[UnitOut]
    items: list[ItemOut]
    report: ValidationReport  # live rules on the current items
    unranked_units: list[int]
    source_warnings: list[str]
    sheet_link: str | None
    approvals: list[ApprovalOut]
    drafted_by: list[dict[str, Any]]
    job_id: UUID | None
    can_edit: bool
    can_submit: bool
    can_review: bool
    can_release: bool


class ResourcesView(BaseModel):
    syllabus_version_id: UUID
    offering_id: UUID
    current: ResourceListOut | None
    active_job_id: UUID | None = None  # a search/re-check still running (survives reloads)
    can_generate: bool


def _rules(request: Request) -> ResourceRules:
    s = request.app.state.settings
    return ResourceRules(
        language=s.resources_language,
        min_per_unit=s.resources_min_per_unit,
        max_per_unit=s.resources_max_per_unit,
        max_video_minutes=s.resources_max_video_minutes,
    )


async def _syllabus(ctx: Ctx, version_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        ctx.conn,
        "select v.id, v.offering_id, v.status::text as status, o.faculty_id, c.department_id "
        "from app.syllabus_versions v join app.course_offerings o on o.id = v.offering_id "
        "join app.courses c on c.id = o.course_id where v.id = %s",
        (version_id,),
    )
    if row is None:
        raise not_found()
    return row


async def _list(ctx: Ctx, list_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        ctx.conn,
        "select rl.*, rl.status::text as status_text, o.faculty_id, c.department_id "
        "from app.resource_lists rl join app.course_offerings o on o.id = rl.offering_id "
        "join app.courses c on c.id = o.course_id where rl.id = %s",
        (list_id,),
    )
    if row is None:
        raise not_found()
    last = await fetch_one(
        ctx.conn,
        "select actor_id from app.approvals where entity_type = 'resource_list' "
        "and entity_id = %s and to_state = 'submitted' order by created_at desc limit 1",
        (list_id,),
    )
    row["submitted_by"] = last["actor_id"] if last else None
    return row


def _resource(r: dict[str, Any]) -> Resource:
    return Resource(
        Kind.COURSE_CONTENT,
        id=r["id"],
        department_id=r["department_id"],
        owner_id=r["faculty_id"],
        created_by=r.get("created_by"),
        submitted_by=r.get("submitted_by"),
        edited_by=frozenset(r.get("edited_by") or []),
        state=r.get("status_text") or r.get("status"),
    )


async def _live_report(
    ctx: Ctx, request: Request, rl: dict[str, Any]
) -> tuple[ValidationReport, list[UnitOut], list[ItemOut]]:
    units = await fetch_all(
        ctx.conn,
        "select id, number, title from app.units where syllabus_version_id = %s "
        "order by position, number",
        (rl["syllabus_version_id"],),
    )
    unit_index = {u["id"]: n for n, u in enumerate(units)}
    rows = await fetch_all(
        ctx.conn,
        "select id, unit_id, position, source, url, type::text as type, confirmed_title, "
        "source_title, source_author, duration_s, co_codes, link_status::text as link_status, "
        "link_reason, checked_at, ai_score::float as ai_score, ai_reason, added_by, removed, "
        "language from app.resource_items where resource_list_id = %s order by position",
        (rl["id"],),
    )
    items = [
        ItemOut(
            id=r["id"],
            unit_id=r["unit_id"],
            unit_index=unit_index.get(r["unit_id"]),
            position=r["position"],
            source=r["source"],
            url=r["url"],
            type=r["type"],
            title=r["confirmed_title"] or r["source_title"] or r["url"],
            confirmed_title=r["confirmed_title"],
            author=r["source_author"],
            duration_s=r["duration_s"],
            co_codes=r["co_codes"] or [],
            link_status=r["link_status"],
            link_reason=r["link_reason"],
            checked_at=r["checked_at"],
            ai_score=r["ai_score"],
            ai_reason=r["ai_reason"],
            added_by=r["added_by"],
            removed=r["removed"],
        )
        for r in rows
    ]
    report = check_list(
        [
            ListItem(
                unit_index=unit_index.get(r["unit_id"], -1),
                type=ResourceType(r["type"]),
                url=r["url"],
                link_status=LinkStatus(r["link_status"]),
                language=r["language"],
                duration_s=r["duration_s"],
                removed=r["removed"],
            )
            for r in rows
        ],
        len(units),
        _rules(request),
    )
    unit_out = [
        UnitOut(index=n, id=u["id"], number=u["number"], title=u["title"])
        for n, u in enumerate(units)
    ]
    return report, unit_out, items


async def _out(ctx: Ctx, request: Request, rl: dict[str, Any]) -> ResourceListOut:
    report, units, items = await _live_report(ctx, request, rl)
    stored = rl.get("validation_report") or {}
    approvals = await fetch_all(
        ctx.conn,
        "select a.to_state::text as to_state, a.comment, a.created_at, "
        "coalesce(a.actor_name, nullif(p.full_name, ''), p.email) as actor_name "
        "from app.approvals a "
        "left join app.profiles p on p.id = a.actor_id "
        "where a.entity_type = 'resource_list' and a.entity_id = %s order by a.created_at",
        (rl["id"],),
    )
    drafted = await fetch_all(
        ctx.conn, "select model, calls from app.resource_list_draft_models(%s)", (rl["id"],)
    )
    resource = _resource(rl)
    editable = rl["status_text"] in ("draft", "changes_requested")
    return ResourceListOut(
        id=rl["id"],
        version=rl["version"],
        status=rl["status_text"],
        syllabus_version_id=rl["syllabus_version_id"],
        offering_id=rl["offering_id"],
        units=units,
        items=items,
        report=report,
        unranked_units=list(stored.get("unranked_units") or []),
        source_warnings=list(stored.get("source_warnings") or []),
        sheet_link=rl.get("sheet_link"),
        approvals=[ApprovalOut.model_validate(a) for a in approvals],
        drafted_by=drafted,
        job_id=rl["workflow_execution_id"],
        can_edit=editable and is_allowed(ctx.user, Action.UPDATE, resource),
        can_submit=editable and report.passed and is_allowed(ctx.user, Action.SUBMIT, resource),
        can_review=rl["status_text"] == "submitted"
        and is_allowed(ctx.user, Action.APPROVE, resource),
        can_release=rl["status_text"] == "approved"
        and is_allowed(ctx.user, Action.RELEASE, resource),
    )


@router.get("/syllabus-versions/{version_id}/resources", response_model=ResourcesView)
async def get_resources(version_id: UUID, request: Request, ctx: Ctx) -> ResourcesView:
    sv = await _syllabus(ctx, version_id)
    authorize(ctx.user, Action.READ, _resource({**sv, "status": None}))
    latest = await fetch_one(
        ctx.conn,
        "select id from app.resource_lists where syllabus_version_id = %s "
        "order by version desc limit 1",
        (version_id,),
    )
    current = await _out(ctx, request, await _list(ctx, latest["id"])) if latest else None
    open_list = current is not None and current.status in (
        "draft",
        "changes_requested",
        "submitted",
    )
    active = await fetch_one(
        ctx.conn,
        "select id from ops.workflow_executions where offering_id = %s "
        "and graph in ('resource_curate', 'resource_recheck') and status in ('queued', 'running') "
        "order by created_at desc limit 1",
        (sv["offering_id"],),
    )
    return ResourcesView(
        syllabus_version_id=version_id,
        offering_id=sv["offering_id"],
        current=current,
        active_job_id=active["id"] if active else None,
        can_generate=sv["status"] == "locked"
        and not open_list
        and is_allowed(ctx.user, Action.CREATE, _resource({**sv, "status": None})),
    )


@router.get("/resource-lists/{list_id}", response_model=ResourceListOut)
async def get_resource_list(list_id: UUID, request: Request, ctx: Ctx) -> ResourceListOut:
    rl = await _list(ctx, list_id)
    authorize(ctx.user, Action.READ, _resource(rl))
    return await _out(ctx, request, rl)


@router.post(
    "/syllabus-versions/{version_id}/resources/generate",
    status_code=status.HTTP_202_ACCEPTED,
)
async def generate_resources(version_id: UUID, request: Request, ctx: Ctx) -> dict[str, Any]:
    sv = await _syllabus(ctx, version_id)
    authorize(ctx.user, Action.CREATE, _resource({**sv, "status": None}))
    if sv["status"] != "locked":
        raise conflict("Lock the syllabus first.", "SYLLABUS_NOT_LOCKED")
    open_list = await fetch_one(
        ctx.conn,
        "select id from app.resource_lists where syllabus_version_id = %s "
        "and status in ('draft', 'changes_requested', 'submitted')",
        (version_id,),
    )
    if open_list:
        raise conflict("Finish the open resource list first.", "OPEN_VERSION_EXISTS")
    job = await _enqueue(
        ctx,
        request,
        task="viit:resource_curate",
        offering_id=sv["offering_id"],
        args={"offering_id": str(sv["offering_id"]), "syllabus_version_id": str(version_id)},
        lock=f"resources:{version_id}",
        key=f"resources:{version_id}:{uuid.uuid4()}",
    )
    await audit(
        ctx,
        "resources.generate",
        entity_type="syllabus_version",
        entity_id=version_id,
        department_id=sv["department_id"],
        details={"job_id": str(job["execution_id"])},
    )
    return {"job_id": job["execution_id"]}


class ItemEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    removed: bool | None = None
    confirmed_title: str | None = Field(default=None, min_length=1, max_length=300)
    type: TypeName | None = None
    co_codes: list[str] | None = None
    position: int | None = None


class ItemsEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[ItemEdit] = Field(max_length=500)


async def _store_report(ctx: Ctx, request: Request, rl: dict[str, Any]) -> ValidationReport:
    report, _, _ = await _live_report(ctx, request, rl)
    stored = dict(rl.get("validation_report") or {})
    stored.update(report.model_dump(mode="json"))
    await ctx.conn.execute(
        "update app.resource_lists set validation_report = %s where id = %s",
        (Jsonb(stored), rl["id"]),
    )
    return report


@router.put("/resource-lists/{list_id}/items", response_model=ResourceListOut)
async def edit_items(list_id: UUID, body: ItemsEdit, request: Request, ctx: Ctx) -> ResourceListOut:
    rl = await _list(ctx, list_id)
    authorize(ctx.user, Action.UPDATE, _resource(rl))
    if rl["status_text"] not in ("draft", "changes_requested"):
        raise conflict("This version is locked.", "LOCKED")
    for e in body.items:
        fields = e.model_dump(exclude_unset=True, exclude={"id"})
        if not fields:
            continue
        cols = ", ".join(f"{k} = %s" for k in fields)  # keys from the fixed ItemEdit model
        result = await ctx.conn.execute(
            f"update app.resource_items set {cols} where id = %s and resource_list_id = %s",  # noqa: S608
            (*fields.values(), e.id, list_id),
        )
        if result.rowcount != 1:
            raise not_found("Item not found")
    report = await _store_report(ctx, request, await _list(ctx, list_id))
    await audit(
        ctx,
        "resources.edit",
        entity_type="resource_list",
        entity_id=list_id,
        department_id=rl["department_id"],
        details={"items": len(body.items), "passed": report.passed},
    )
    return await _out(ctx, request, await _list(ctx, list_id))


class ItemAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit_id: UUID
    url: str = Field(min_length=10, max_length=2000, pattern=r"^https?://\S+$")
    type: TypeName
    title: str = Field(min_length=1, max_length=300)


@router.post("/resource-lists/{list_id}/items", status_code=status.HTTP_202_ACCEPTED)
async def add_item(list_id: UUID, body: ItemAdd, request: Request, ctx: Ctx) -> dict[str, Any]:
    rl = await _list(ctx, list_id)
    authorize(ctx.user, Action.UPDATE, _resource(rl))
    if rl["status_text"] not in ("draft", "changes_requested"):
        raise conflict("This version is locked.", "LOCKED")
    unit = await fetch_one(
        ctx.conn,
        "select 1 from app.units where id = %s and syllabus_version_id = %s",
        (body.unit_id, rl["syllabus_version_id"]),
    )
    if unit is None:
        raise unprocessable("That unit is not in this syllabus.", "UNKNOWN_UNIT")
    row = await fetch_one(
        ctx.conn,
        "insert into app.resource_items (resource_list_id, unit_id, url, type, confirmed_title, "
        "source, added_by, position) values (%s, %s, %s, %s, %s, 'faculty', 'faculty', "
        "(select coalesce(max(position), 0) + 1 from app.resource_items "
        "where resource_list_id = %s)) "
        "on conflict (resource_list_id, url) do nothing returning id",
        (list_id, body.unit_id, body.url, body.type, body.title, list_id),
    )
    if row is None:
        raise conflict("This URL is already in the list.", "DUPLICATE_URL")
    job = await _recheck(ctx, request, rl)
    await audit(
        ctx,
        "resources.add_item",
        entity_type="resource_list",
        entity_id=list_id,
        department_id=rl["department_id"],
        details={"item_id": str(row["id"])},
    )
    return {"item_id": row["id"], "job_id": job["execution_id"]}


async def _queued_recheck(ctx: Ctx, list_id: UUID) -> dict[str, Any] | None:
    return await fetch_one(
        ctx.conn,
        "select id as execution_id from ops.workflow_executions where graph = 'resource_recheck' "
        "and status = 'queued' and idempotency_key like %s order by created_at desc limit 1",
        (f"resources-recheck:{list_id}:%",),
    )


async def _recheck(ctx: Ctx, request: Request, rl: dict[str, Any]) -> dict[str, Any]:
    """Queue a re-check of every item, or reuse one that is still queued: it reads the items
    when it runs, so a link added now is checked too (and is never lost to a 409)."""
    queued = await _queued_recheck(ctx, rl["id"])
    if queued is not None:
        return queued
    try:
        async with ctx.conn.transaction():  # savepoint: a lost race must not undo the caller
            return await _enqueue(
                ctx,
                request,
                task="viit:resource_recheck",
                offering_id=rl["offering_id"],
                args={"resource_list_id": str(rl["id"])},
                lock=f"resources-recheck:{rl['id']}",
                key=f"resources-recheck:{rl['id']}:{uuid.uuid4()}",
            )
    except psycopg.errors.UniqueViolation:  # another request queued it a moment ago
        queued = await _queued_recheck(ctx, rl["id"])
        if queued is None:  # pragma: no cover - the queued job has just started
            raise
        return queued


@router.post("/resource-lists/{list_id}/recheck", status_code=status.HTTP_202_ACCEPTED)
async def recheck(list_id: UUID, request: Request, ctx: Ctx) -> dict[str, Any]:
    rl = await _list(ctx, list_id)
    authorize(ctx.user, Action.UPDATE, _resource(rl))
    job = await _recheck(ctx, request, rl)
    await audit(
        ctx,
        "resources.recheck",
        entity_type="resource_list",
        entity_id=list_id,
        department_id=rl["department_id"],
    )
    return {"job_id": job["execution_id"]}


async def _transition(
    ctx: Ctx, request: Request, list_id: UUID, action: Action, to_state: str, comment: str | None
) -> ResourceListOut:
    rl = await _list(ctx, list_id)
    authorize(ctx.user, action, _resource(rl))
    if action == Action.SUBMIT:
        if rl["status_text"] not in ("draft", "changes_requested"):
            raise conflict("Only a draft can be submitted.", "NOT_SUBMITTABLE")
        report = await _store_report(ctx, request, rl)
        if not report.passed:
            raise unprocessable(
                "Fix the errors before submitting.",
                "VALIDATION_FAILED",
                report=report.model_dump(mode="json"),
            )
    elif action == Action.RELEASE:
        if rl["status_text"] != "approved":
            raise conflict("Only an approved list can be released.", "NOT_APPROVED")
    elif rl["status_text"] != "submitted":
        raise conflict("Only a submitted list can be reviewed.", "NOT_SUBMITTED")
    await use_job_queue(ctx, request)
    await ctx.conn.execute(
        "insert into app.approvals (offering_id, entity_type, entity_id, entity_version, "
        "from_state, to_state, actor_id, comment) "
        "values (%s, 'resource_list', %s, %s, %s, %s, %s, %s)",
        (
            rl["offering_id"],
            list_id,
            rl["version"],
            rl["status_text"],
            to_state,
            ctx.user.id,
            comment,
        ),
    )
    await audit(
        ctx,
        f"resource_list.{action.value}",
        entity_type="resource_list",
        entity_id=list_id,
        department_id=rl["department_id"],
        details={"from": rl["status_text"], "to": to_state, "has_comment": bool(comment)},
    )
    return await _out(ctx, request, await _list(ctx, list_id))


@router.post("/resource-lists/{list_id}/submit", response_model=ResourceListOut)
async def submit(
    list_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> ResourceListOut:
    return await _transition(
        ctx, request, list_id, Action.SUBMIT, "submitted", (body or ReviewIn()).comment
    )


@router.post("/resource-lists/{list_id}/approve", response_model=ResourceListOut)
async def approve(
    list_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> ResourceListOut:
    return await _transition(
        ctx, request, list_id, Action.APPROVE, "approved", (body or ReviewIn()).comment
    )


@router.post("/resource-lists/{list_id}/request-changes", response_model=ResourceListOut)
async def request_changes(
    list_id: UUID, body: ReviewIn, request: Request, ctx: Ctx
) -> ResourceListOut:
    if not (body.comment or "").strip():
        raise unprocessable("Say what should change.", "COMMENT_REQUIRED")
    return await _transition(
        ctx, request, list_id, Action.REQUEST_CHANGES, "changes_requested", body.comment
    )


@router.post("/resource-lists/{list_id}/release", response_model=ResourceListOut)
async def release(
    list_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> ResourceListOut:
    return await _transition(
        ctx, request, list_id, Action.RELEASE, "released", (body or ReviewIn()).comment
    )
