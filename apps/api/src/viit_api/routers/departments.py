"""Departments: read by every active user, written by admin."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Response, status
from viit_core.db import fetch_all, fetch_one
from viit_schemas.academic import DepartmentIn, DepartmentOut, DepartmentUpdate

from viit_api.audit import audit
from viit_api.auth import forbidden
from viit_api.authz import Action, Kind, Resource, authorize, authorize_list, is_allowed
from viit_api.crud import delete_by_id, not_found, update_by_id
from viit_api.deps import Ctx

router = APIRouter(prefix="/departments", tags=["departments"])

COLUMNS = "id, code, name"


def _resource(dept_id: UUID | None = None) -> Resource:
    return Resource(Kind.DEPARTMENT, id=dept_id, department_id=dept_id)


@router.get("", response_model=list[DepartmentOut])
async def list_departments(ctx: Ctx) -> list[DepartmentOut]:
    authorize_list(ctx.user, Kind.DEPARTMENT)
    rows = await fetch_all(ctx.conn, "select id, code, name from app.departments order by code")
    return [
        DepartmentOut.model_validate(r)
        for r in rows
        if is_allowed(ctx.user, Action.READ, _resource(r["id"]))
    ]


@router.post("", response_model=DepartmentOut, status_code=status.HTTP_201_CREATED)
async def create_department(body: DepartmentIn, ctx: Ctx) -> DepartmentOut:
    authorize(ctx.user, Action.CREATE, _resource())
    row = await fetch_one(
        ctx.conn,
        "insert into app.departments (code, name) values (%s, %s) returning id, code, name",
        (body.code, body.name),
    )
    if row is None:
        raise RuntimeError("insert returned no row")
    await audit(
        ctx,
        "department.create",
        entity_type="department",
        entity_id=row["id"],
        department_id=row["id"],
        details={"code": body.code},
    )
    return DepartmentOut.model_validate(row)


@router.patch("/{department_id}", response_model=DepartmentOut)
async def update_department(department_id: UUID, body: DepartmentUpdate, ctx: Ctx) -> DepartmentOut:
    existing = await fetch_one(
        ctx.conn, "select id, code, name from app.departments where id = %s", (department_id,)
    )
    if existing is None:
        raise not_found()
    authorize(ctx.user, Action.UPDATE, _resource(department_id))
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        return DepartmentOut.model_validate(existing)
    row = await update_by_id(ctx.conn, "departments", department_id, changes, COLUMNS)
    if row is None:
        raise forbidden()
    await audit(
        ctx,
        "department.update",
        entity_type="department",
        entity_id=department_id,
        department_id=department_id,
        details={"fields": sorted(changes)},
    )
    return DepartmentOut.model_validate(row)


@router.delete("/{department_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_department(department_id: UUID, ctx: Ctx) -> Response:
    existing = await fetch_one(
        ctx.conn, "select id from app.departments where id = %s", (department_id,)
    )
    if existing is None:
        raise not_found()
    authorize(ctx.user, Action.DELETE, _resource(department_id))
    if not await delete_by_id(ctx.conn, "departments", department_id):
        raise forbidden()
    await audit(
        ctx,
        "department.delete",
        entity_type="department",
        entity_id=department_id,
        department_id=department_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
