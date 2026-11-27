"""Course offerings: admin and the department's HoD manage them; faculty see their own."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status
from viit_core.db import fetch_all, fetch_one
from viit_schemas.academic import OfferingIn, OfferingOut, OfferingUpdate

from viit_api.audit import audit
from viit_api.auth import forbidden
from viit_api.authz import Action, Kind, Resource, authorize, authorize_list, is_allowed
from viit_api.crud import delete_by_id, not_found, update_by_id
from viit_api.deps import Ctx

router = APIRouter(prefix="/offerings", tags=["offerings"])

SELECT = (
    "select o.id, o.course_id, c.department_id, o.academic_year, o.semester, o.section, "
    "o.faculty_id, o.calendar_id "
    "from app.course_offerings o join app.courses c on c.id = o.course_id"
)
RETURNING = "id, course_id, academic_year, semester, section, faculty_id, calendar_id"


def _resource(row: dict[str, Any]) -> Resource:
    return Resource(
        Kind.OFFERING,
        id=row.get("id"),
        department_id=row["department_id"],
        owner_id=row.get("faculty_id"),
    )


async def _get(ctx: Ctx, offering_id: UUID) -> dict[str, Any]:
    row = await fetch_one(ctx.conn, SELECT + " where o.id = %s", (offering_id,))
    if row is None:
        raise not_found()
    return row


@router.get("", response_model=list[OfferingOut])
async def list_offerings(ctx: Ctx) -> list[OfferingOut]:
    authorize_list(ctx.user, Kind.OFFERING)
    rows = await fetch_all(ctx.conn, SELECT + " order by o.academic_year, c.code, o.section")
    return [
        OfferingOut.model_validate(r)
        for r in rows
        if is_allowed(ctx.user, Action.READ, _resource(r))
    ]


@router.get("/{offering_id}", response_model=OfferingOut)
async def get_offering(offering_id: UUID, ctx: Ctx) -> OfferingOut:
    row = await _get(ctx, offering_id)
    authorize(ctx.user, Action.READ, _resource(row))
    return OfferingOut.model_validate(row)


@router.post("", response_model=OfferingOut, status_code=status.HTTP_201_CREATED)
async def create_offering(body: OfferingIn, ctx: Ctx) -> OfferingOut:
    course = await fetch_one(
        ctx.conn, "select department_id from app.courses where id = %s", (body.course_id,)
    )
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Unknown course"
        )
    department_id = course["department_id"]
    authorize(ctx.user, Action.CREATE, Resource(Kind.OFFERING, department_id=department_id))
    row = await fetch_one(
        ctx.conn,
        "insert into app.course_offerings "
        "(course_id, academic_year, semester, section, faculty_id, calendar_id) "
        "values (%s, %s, %s, %s, %s, %s) "
        "returning id, course_id, academic_year, semester, section, faculty_id, calendar_id",
        (
            body.course_id,
            body.academic_year,
            body.semester,
            body.section,
            body.faculty_id,
            body.calendar_id,
        ),
    )
    if row is None:
        raise RuntimeError("insert returned no row")
    await audit(
        ctx,
        "offering.create",
        entity_type="offering",
        entity_id=row["id"],
        department_id=department_id,
    )
    return OfferingOut.model_validate({**row, "department_id": department_id})


@router.patch("/{offering_id}", response_model=OfferingOut)
async def update_offering(offering_id: UUID, body: OfferingUpdate, ctx: Ctx) -> OfferingOut:
    existing = await _get(ctx, offering_id)
    authorize(ctx.user, Action.UPDATE, _resource(existing))
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        return OfferingOut.model_validate(existing)
    row = await update_by_id(ctx.conn, "course_offerings", offering_id, changes, RETURNING)
    if row is None:
        raise forbidden()
    await audit(
        ctx,
        "offering.update",
        entity_type="offering",
        entity_id=offering_id,
        department_id=existing["department_id"],
        details={"fields": sorted(changes)},
    )
    return OfferingOut.model_validate({**row, "department_id": existing["department_id"]})


@router.delete("/{offering_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_offering(offering_id: UUID, ctx: Ctx) -> Response:
    existing = await _get(ctx, offering_id)
    authorize(ctx.user, Action.DELETE, _resource(existing))
    if not await delete_by_id(ctx.conn, "course_offerings", offering_id):
        raise forbidden()
    await audit(
        ctx,
        "offering.delete",
        entity_type="offering",
        entity_id=offering_id,
        department_id=existing["department_id"],
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
