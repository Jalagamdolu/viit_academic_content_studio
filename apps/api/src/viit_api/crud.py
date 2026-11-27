"""Small SQL helpers shared by the routers. Table and column names come from code, never input."""

from __future__ import annotations

from typing import Any, LiteralString
from uuid import UUID

from fastapi import HTTPException, status
from psycopg import sql
from viit_core.db import Conn, fetch_one


def not_found(what: str = "Not found") -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=what)


async def update_by_id(
    conn: Conn,
    table: LiteralString,
    row_id: UUID,
    changes: dict[str, Any],
    returning: LiteralString,
) -> dict[str, Any] | None:
    """UPDATE app.<table> SET <changes> WHERE id = row_id RETURNING <returning>."""
    query = sql.SQL(
        "update {table} set {assignments} where id = {id} returning {returning}"
    ).format(
        table=sql.Identifier("app", table),
        assignments=sql.SQL(", ").join(
            sql.SQL("{} = {}").format(sql.Identifier(col), sql.Placeholder()) for col in changes
        ),
        id=sql.Placeholder(),
        returning=sql.SQL(returning),
    )
    return await fetch_one(conn, query, [*changes.values(), row_id])


async def delete_by_id(conn: Conn, table: LiteralString, row_id: UUID) -> bool:
    query = sql.SQL("delete from {table} where id = %s").format(table=sql.Identifier("app", table))
    cur = await conn.execute(query, (row_id,))
    return cur.rowcount == 1
