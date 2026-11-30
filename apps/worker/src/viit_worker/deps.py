"""Everything a task needs, built once per worker process (tests inject fakes)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from viit_core.config import Settings
from viit_core.db import assert_safe_conninfo, create_pool
from viit_core.storage import Storage, SupabaseStorage
from viit_documents.gotenberg import DocxConverter, GotenbergClient
from viit_llm.llm import LlmClient
from viit_llm.store import PostgresCallStore
from viit_llm.transport import GoogleGenAITransport


@dataclass
class WorkerDeps:
    settings: Settings
    pool: AsyncConnectionPool  # role worker_app
    storage: Storage
    converter: DocxConverter
    llm: LlmClient
    checkpointer: Any = None  # LangGraph AsyncPostgresSaver (tables in ops)
    checkpointer_pool: AsyncConnectionPool | None = None


_deps: WorkerDeps | None = None


def set_deps(deps: WorkerDeps | None) -> None:
    global _deps
    _deps = deps


def get_deps() -> WorkerDeps:
    if _deps is None:
        raise RuntimeError("worker dependencies are not initialised")
    return _deps


def create_checkpointer_pool(conninfo: str, *, max_size: int = 4) -> AsyncConnectionPool:
    """Pool for the LangGraph checkpointer: autocommit, dict rows, no prepared statements,
    search_path=ops (its tables are created by migration; setup() is never called)."""
    assert_safe_conninfo(conninfo)
    return AsyncConnectionPool(
        conninfo,
        min_size=1,
        max_size=max_size,
        open=False,
        kwargs={
            "autocommit": True,
            "prepare_threshold": None,
            "row_factory": dict_row,
            "options": "-c search_path=ops",
        },
    )


def create_checkpointer(pool: AsyncConnectionPool) -> Any:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    return AsyncPostgresSaver(conn=pool)  # type: ignore[arg-type]


def build_deps(settings: Settings) -> WorkerDeps:
    pool = create_pool(
        settings.worker_database_url,
        min_size=1,
        max_size=max(2, settings.db_pool_max_size // 2),
    )
    transport = (
        GoogleGenAITransport(settings.gemini_api_key, timeout_s=settings.llm_timeout_s)
        if settings.gemini_api_key
        else None
    )
    checkpointer_pool = create_checkpointer_pool(settings.worker_database_url)
    return WorkerDeps(
        settings=settings,
        pool=pool,
        storage=SupabaseStorage(settings.supabase_url, settings.supabase_storage_key),
        converter=GotenbergClient(settings.gotenberg_url),
        llm=LlmClient(
            transport=transport,
            store=PostgresCallStore(pool),
            run_token_budget=settings.llm_run_token_budget,
            max_concurrency=settings.llm_max_concurrency,
        ),
        checkpointer=create_checkpointer(checkpointer_pool),
        checkpointer_pool=checkpointer_pool,
    )
