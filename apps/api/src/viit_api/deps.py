"""Per-request dependencies: authenticate, open the user's transaction, load roles."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated, Any
from uuid import UUID

import jwt
import structlog
from fastapi import Depends, Header, HTTPException, Request, status
from starlette.concurrency import run_in_threadpool
from viit_core.config import Settings
from viit_core.db import Conn, fetch_all, fetch_one, user_transaction
from viit_core.logging import get_logger

from viit_api.auth import (
    CurrentUser,
    Role,
    RoleGrant,
    TokenVerifier,
    bearer_token,
    email_allowed,
    forbidden,
    unauthorized,
)

log = get_logger("viit_api.auth")


@dataclass(frozen=True)
class RequestContext:
    user: CurrentUser
    conn: Conn


def _service_unavailable(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)


async def _verify(verifier: TokenVerifier | None, token: str) -> dict[str, Any]:
    if verifier is None:
        raise _service_unavailable("Authentication is not configured")
    try:
        return await run_in_threadpool(verifier.verify, token)
    except jwt.PyJWKClientConnectionError as exc:
        log.warning("auth.jwks_unreachable")
        raise _service_unavailable("Cannot reach the sign-in key server") from exc
    except jwt.PyJWTError as exc:
        log.info("auth.invalid_token", reason=type(exc).__name__)
        raise unauthorized("Invalid or expired token") from exc


async def load_user(conn: Conn) -> CurrentUser:
    """Load the signed-in user's profile and roles (runs under RLS as that user)."""
    profile = await fetch_one(
        conn,
        "select id, email, full_name, active from app.profiles where id = app.current_user_id()",
    )
    if profile is None:
        raise forbidden("No profile for this account")
    if not profile["active"]:
        raise forbidden("This account is inactive")
    rows = await fetch_all(
        conn,
        "select role::text as role, department_id from app.user_roles "
        "where user_id = app.current_user_id()",
    )
    grants = frozenset(RoleGrant(Role(r["role"]), r["department_id"]) for r in rows)
    return CurrentUser(
        id=UUID(str(profile["id"])),
        email=profile["email"],
        full_name=profile["full_name"],
        grants=grants,
    )


async def get_context(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> AsyncIterator[RequestContext]:
    """Authenticate the request and yield the user plus their open transaction.

    The transaction commits after the endpoint returns and rolls back on any error.
    """
    token = bearer_token(authorization)
    settings: Settings = request.app.state.settings
    claims = await _verify(request.app.state.verifier, token)
    if not email_allowed(claims.get("email"), settings.allowed_email_domain):
        log.info("auth.domain_rejected")
        raise forbidden("This account's domain is not allowed")
    pool = request.app.state.pool
    if pool is None:
        raise _service_unavailable("Database is not configured")
    async with user_transaction(pool, claims) as conn:
        user = await load_user(conn)
        structlog.contextvars.bind_contextvars(user_id=str(user.id))
        yield RequestContext(user=user, conn=conn)


Ctx = Annotated[RequestContext, Depends(get_context)]
