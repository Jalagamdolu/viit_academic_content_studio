"""Courses: read by every active user; written by admin or the department's HoD."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Response, status
from viit_core.db import fetch_all, fetch_one
from viit_schemas.academic import CourseIn, CourseOut, CourseUpdate

from viit_api.audit import audit
from viit_api.auth import forbidden
from viit_api.authz import Action, Kind, Resource, authorize, authorize_list, is_allowed
from viit_api.crud import delete_by_id, not_found, update_by_id
from viit_api.deps import Ctx

router = APIRouter(prefix="/courses", tags=["courses"])

COLUMNS = "id, department_id, program_id, regulation_id, code, title, credits::float as credits"


def _resource(row: dict[str, Any]) -> Resource:
    return Resource(Kind.COURSE, id=row.get("id"), department_id=row["department_id"])


@router.get("", response_model=list[CourseOut])
async def list_courses(ctx: Ctx) -> list[CourseOut]:
    authorize_list(ctx.user, Kind.COURSE)
    rows = await fetch_all(
        ctx.conn,
        "select id, department_id, program_id, regulation_id, code, title, "
        "credits::float as credits from app.courses order by code",
    )
    return [
        CourseOut.model_validate(r) for r in rows if is_allowed(ctx.user, Action.READ, _resource(r))
    ]


@router.post("", response_model=CourseOut, status_code=status.HTTP_201_CREATED)
async def create_course(body: CourseIn, ctx: Ctx) -> CourseOut:
    authorize(ctx.user, Action.CREATE, Resource(Kind.COURSE, department_id=body.department_id))
    row = await fetch_one(
        ctx.conn,
        "insert into app.courses (department_id, program_id, regulation_id, code, title, credits) "
        "values (%s, %s, %s, %s, %s, %s) returning id, department_id, program_id, regulation_id, "
        "code, title, credits::float as credits",
        (
            body.department_id,
            body.program_id,
            body.regulation_id,
            body.code,
            body.title,
            body.credits,
        ),
    )
    if row is None:
        raise RuntimeError("insert returned no row")
    await audit(
        ctx,
        "course.create",
        entity_type="course",
        entity_id=row["id"],
        department_id=body.department_id,
        details={"code": body.code},
    )
    return CourseOut.model_validate(row)


@router.patch("/{course_id}", response_model=CourseOut)
async def update_course(course_id: UUID, body: CourseUpdate, ctx: Ctx) -> CourseOut:
    existing = await fetch_one(
        ctx.conn,
        "select id, department_id, program_id, regulation_id, code, title, "
        "credits::float as credits from app.courses where id = %s",
        (course_id,),
    )
    if existing is None:
        raise not_found()
    authorize(ctx.user, Action.UPDATE, _resource(existing))
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        return CourseOut.model_validate(existing)
    row = await update_by_id(ctx.conn, "courses", course_id, changes, COLUMNS)
    if row is None:
        raise forbidden()
    await audit(
        ctx,
        "course.update",
        entity_type="course",
        entity_id=course_id,
        department_id=existing["department_id"],
        details={"fields": sorted(changes)},
    )
    return CourseOut.model_validate(row)


@router.delete("/{course_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_course(course_id: UUID, ctx: Ctx) -> Response:
    existing = await fetch_one(
        ctx.conn, "select id, department_id from app.courses where id = %s", (course_id,)
    )
    if existing is None:
        raise not_found()
    authorize(ctx.user, Action.DELETE, _resource(existing))
    if not await delete_by_id(ctx.conn, "courses", course_id):
        raise forbidden()
    await audit(
        ctx,
        "course.delete",
        entity_type="course",
        entity_id=course_id,
        department_id=existing["department_id"],
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
