"""Everything a task needs, built once per worker process (tests inject fakes)."""

from __future__ import annotations

from dataclasses import dataclass

from psycopg_pool import AsyncConnectionPool
from viit_core.config import Settings
from viit_core.db import create_pool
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


_deps: WorkerDeps | None = None


def set_deps(deps: WorkerDeps | None) -> None:
    global _deps
    _deps = deps


def get_deps() -> WorkerDeps:
    if _deps is None:
        raise RuntimeError("worker dependencies are not initialised")
    return _deps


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
    return WorkerDeps(
        settings=settings,
        pool=pool,
        storage=SupabaseStorage(settings.supabase_url, settings.supabase_storage_key),
        converter=GotenbergClient(settings.gotenberg_url),
        llm=LlmClient(
            transport=transport,
            store=PostgresCallStore(pool),
            run_token_budget=settings.llm_run_token_budget,
        ),
    )
