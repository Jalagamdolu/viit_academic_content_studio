"""Database access helpers (psycopg 3 + psycopg_pool).

FastAPI is the only door to the data (rule 3). Every request runs inside
`user_transaction()`, which does:
  1. `SET LOCAL ROLE authenticated`
  2. `select set_config('request.jwt.claims', <claims json>, true)`
so the Postgres RLS policies act as a backstop behind `authorize()`.

Prepared statements are off (`prepare_threshold=None`) so the pool works behind
Supabase's transaction pooler (Supavisor, port 6543).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any, LiteralString

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

Conn = psycopg.AsyncConnection[Any]
Query = LiteralString | sql.Composed | sql.SQL

# Roles that must never be used by the API or worker (they bypass RLS or own everything).
FORBIDDEN_DB_USERS = frozenset(
    {
        "postgres",
        "supabase_admin",
        "service_role",
        "authenticator",
        "supabase_auth_admin",
        "supabase_storage_admin",
    }
)


class UnsafeDatabaseRoleError(RuntimeError):
    """Raised when a process is configured with a privileged database role."""


def db_user_from_url(url: str) -> str:
    """Return the user name in a libpq connection string or URL ('' if none)."""
    user = conninfo_to_dict(url).get("user") or ""
    # Supavisor encodes the project ref as `user.projectref`.
    return str(user).split(".", 1)[0]


def assert_safe_conninfo(url: str) -> None:
    """Refuse connection strings that use a privileged role."""
    user = db_user_from_url(url)
    if not user:
        raise UnsafeDatabaseRoleError("DATABASE_URL must name a role (e.g. api_app)")
    if user in FORBIDDEN_DB_USERS:
        raise UnsafeDatabaseRoleError(f"refusing to connect as privileged role {user!r}")


async def assert_least_privilege(conn: Conn) -> str:
    """Check the live session role is not superuser and cannot bypass RLS."""
    cur = await conn.execute(
        "select current_user, rolsuper, rolbypassrls from pg_roles where rolname = current_user"
    )
    row = await cur.fetchone()
    if row is None:
        raise UnsafeDatabaseRoleError("could not read current role")
    name, is_super, bypass_rls = row
    if is_super or bypass_rls or name in FORBIDDEN_DB_USERS:
        raise UnsafeDatabaseRoleError(f"role {name!r} is privileged; use api_app / worker_app")
    return str(name)


async def _check_new_connection(conn: Conn) -> None:
    """Pool `configure` hook: every new connection must be a least-privilege role."""
    await assert_least_privilege(conn)
    await conn.rollback()


def create_pool(conninfo: str, *, min_size: int = 1, max_size: int = 10) -> AsyncConnectionPool:
    """Create (but do not open) the async pool. Call `await pool.open()` at startup.

    Refuses privileged roles twice: by name before connecting, and by live role
    attributes (superuser / BYPASSRLS) on every new connection.
    """
    assert_safe_conninfo(conninfo)
    return AsyncConnectionPool(
        conninfo,
        min_size=min_size,
        max_size=max_size,
        open=False,
        configure=_check_new_connection,
        kwargs={"prepare_threshold": None, "autocommit": False},
    )


@asynccontextmanager
async def user_transaction(
    pool: AsyncConnectionPool, claims: Mapping[str, Any]
) -> AsyncIterator[Conn]:
    """Run one transaction as the end user: role `authenticated` + their JWT claims.

    Commits when the block exits normally, rolls back on any exception.
    """
    async with pool.connection() as conn, conn.transaction():
        await conn.execute("set local role authenticated")
        await conn.execute(
            "select set_config('request.jwt.claims', %s, true)", (json.dumps(dict(claims)),)
        )
        yield conn


async def fetch_all(conn: Conn, query: Query, params: Any = None) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)
        return await cur.fetchall()


async def fetch_one(conn: Conn, query: Query, params: Any = None) -> dict[str, Any] | None:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)
        return await cur.fetchone()
