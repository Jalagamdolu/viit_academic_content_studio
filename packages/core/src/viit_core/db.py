"""Database access helpers (psycopg 3).

FastAPI is the only door to the data (rule 3). Every request transaction will:
  1. `SET LOCAL role authenticated`
  2. `select set_config('request.jwt.claims', <claims json>, true)`
so Postgres RLS policies act as a backstop behind `authorize()`.

TODO(phase-2): implement `user_transaction()` and a shared connection pool.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

import psycopg


@asynccontextmanager
async def user_transaction(
    conn: psycopg.AsyncConnection[Any], claims: Mapping[str, Any]
) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    """Open a transaction that runs as the end user (role + JWT claims). Not implemented yet."""
    raise NotImplementedError("Phase 2: SET LOCAL role + request.jwt.claims per transaction")
    yield conn  # pragma: no cover
