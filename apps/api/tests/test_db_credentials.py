"""The API must never connect with service-role or superuser credentials."""

from __future__ import annotations

import asyncio
from pathlib import Path

import psycopg
import pytest
from viit_core.db import (
    FORBIDDEN_DB_USERS,
    UnsafeDatabaseRoleError,
    assert_least_privilege,
    assert_safe_conninfo,
    create_pool,
    db_user_from_url,
)

API_SRC = Path(__file__).resolve().parents[1] / "src" / "viit_api"


@pytest.mark.parametrize("user", sorted(FORBIDDEN_DB_USERS))
def test_pool_refuses_privileged_role_names(user: str) -> None:
    with pytest.raises(UnsafeDatabaseRoleError):
        create_pool(f"postgresql://{user}:pw@localhost:5432/postgres")


def test_supavisor_style_user_is_checked() -> None:
    assert db_user_from_url("postgresql://postgres.abcdef:pw@pooler:6543/postgres") == "postgres"
    with pytest.raises(UnsafeDatabaseRoleError):
        assert_safe_conninfo("postgresql://postgres.abcdef:pw@pooler:6543/postgres")


def test_conninfo_without_user_is_refused() -> None:
    with pytest.raises(UnsafeDatabaseRoleError):
        assert_safe_conninfo("postgresql://localhost:5432/postgres")


def test_api_code_never_reads_service_role_key() -> None:
    offenders = [
        str(p.relative_to(API_SRC))
        for p in API_SRC.rglob("*.py")
        if "SERVICE_ROLE" in p.read_text(encoding="utf-8").upper()
    ]
    assert offenders == []


def test_live_api_connection_is_least_privilege(db_url: str) -> None:
    async def check() -> tuple[str, bool, bool, bool]:
        async with await psycopg.AsyncConnection.connect(db_url) as conn:
            name = await assert_least_privilege(conn)
            cur = await conn.execute(
                "select rolsuper, rolbypassrls, "
                "pg_has_role(current_user, 'service_role', 'MEMBER') "
                "from pg_roles where rolname = current_user"
            )
            row = await cur.fetchone()
            assert row is not None
            return name, row[0], row[1], row[2]

    name, is_super, bypass, service = asyncio.run(check())
    assert name == "api_app"
    assert not is_super and not bypass and not service


def test_privileged_live_role_is_rejected(db_url: str) -> None:
    privileged = db_url.replace("api_app:api-app-local-only", "postgres:postgres")

    async def check() -> None:
        async with await psycopg.AsyncConnection.connect(privileged) as conn:
            await assert_least_privilege(conn)

    with pytest.raises(UnsafeDatabaseRoleError):
        asyncio.run(check())
