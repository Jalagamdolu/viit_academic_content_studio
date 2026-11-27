"""GET /me: the signed-in user's profile and roles."""

from __future__ import annotations

from fastapi import APIRouter
from viit_core.db import fetch_all
from viit_schemas.academic import MeOut, RoleOut

from viit_api.authz import Action, Kind, Resource, authorize
from viit_api.deps import Ctx

router = APIRouter(tags=["me"])


@router.get("/me", response_model=MeOut)
async def get_me(ctx: Ctx) -> MeOut:
    authorize(ctx.user, Action.READ, Resource(Kind.ME, owner_id=ctx.user.id))
    rows = await fetch_all(
        ctx.conn,
        "select ur.role::text as role, ur.department_id, d.code as department_code "
        "from app.user_roles ur left join app.departments d on d.id = ur.department_id "
        "where ur.user_id = app.current_user_id() order by ur.role, d.code",
    )
    return MeOut(
        id=ctx.user.id,
        email=ctx.user.email,
        full_name=ctx.user.full_name,
        roles=[RoleOut.model_validate(r) for r in rows],
    )
