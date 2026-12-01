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
from viit_llm.groq import GroqTransport, RoutingTransport
from viit_llm.llm import LlmClient
from viit_llm.store import PostgresCallStore
from viit_llm.transport import GoogleGenAITransport

from viit_worker.delivery.alerts import Mailer, build_mailer
from viit_worker.delivery.drive import DriveClient, build_drive_client
from viit_worker.delivery.forms import FormsClient, build_forms_client
from viit_worker.delivery.sheets import SheetsClient, build_sheets_client
from viit_worker.resources.linkcheck import LinkChecker, user_agent
from viit_worker.resources.sources import (
    ArxivClient,
    CatalogueSource,
    OpenAlexClient,
    OpenLibraryClient,
    SourceClient,
    WikipediaClient,
    YouTubeClient,
)


@dataclass
class WorkerDeps:
    settings: Settings
    pool: AsyncConnectionPool  # role worker_app
    storage: Storage
    converter: DocxConverter
    llm: LlmClient
    checkpointer: Any = None  # LangGraph AsyncPostgresSaver (tables in ops)
    checkpointer_pool: AsyncConnectionPool | None = None
    drive: DriveClient | None = None  # delivery after release (local folder or Google)
    mailer: Mailer | None = None  # alerts: links only
    sheets: SheetsClient | None = None  # Module 4 export after release
    resource_sources: list[SourceClient] | None = None  # Module 4 free sources
    link_checker: LinkChecker | None = None  # SSRF-guarded
    youtube: YouTubeClient | None = None  # videos.list (re-check, 30-day refresh)
    exam_pool: AsyncConnectionPool | None = None  # role worker_exam: the exam schema only
    forms: FormsClient | None = None  # Module 3 quiz after release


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
    gemini = (
        GoogleGenAITransport(settings.gemini_api_key, timeout_s=settings.llm_timeout_s)
        if settings.gemini_api_key
        else None
    )
    # Groq only as a dev-only rung (config refuses it with a paid key or in production)
    transport: Any = gemini
    if settings.groq_api_key and settings.gemini_key_tier != "paid" and not settings.is_production:
        transport = RoutingTransport(
            gemini,
            GroqTransport(
                settings.groq_api_key,
                base_url=settings.groq_base_url,
                timeout_s=settings.llm_timeout_s,
            ),
        )
    checkpointer_pool = create_checkpointer_pool(settings.worker_database_url)
    drive = build_drive_client(settings)
    ua = user_agent(settings.resources_contact)
    youtube = (
        YouTubeClient(settings.youtube_api_key, user_agent=ua) if settings.youtube_api_key else None
    )
    sources: list[SourceClient] = [
        CatalogueSource(pool),
        *([youtube] if youtube else []),
        OpenAlexClient(settings.openalex_api_key, user_agent=ua),
        WikipediaClient(user_agent=ua),
        OpenLibraryClient(user_agent=ua),
        ArxivClient(user_agent=ua),
    ]
    return WorkerDeps(
        settings=settings,
        pool=pool,
        storage=SupabaseStorage(settings.supabase_url, settings.supabase_storage_key),
        converter=GotenbergClient(
            settings.gotenberg_url,
            username=settings.gotenberg_username,
            password=settings.gotenberg_password,
            timeout_s=settings.gotenberg_timeout_s,
        ),
        llm=LlmClient(
            transport=transport,
            store=PostgresCallStore(pool),
            run_token_budget=settings.llm_run_token_budget,
            max_concurrency=settings.llm_max_concurrency,
        ),
        checkpointer=create_checkpointer(checkpointer_pool),
        checkpointer_pool=checkpointer_pool,
        drive=drive,
        mailer=build_mailer(settings),
        sheets=build_sheets_client(settings, drive),
        forms=build_forms_client(settings, drive),
        resource_sources=sources,
        link_checker=LinkChecker(
            user_agent=ua,
            timeout_s=settings.linkcheck_timeout_s,
            max_bytes=settings.linkcheck_max_bytes,
        ),
        youtube=youtube,
        exam_pool=(
            create_pool(settings.worker_exam_database_url, min_size=1, max_size=2)
            if settings.worker_exam_database_url
            else None
        ),
    )
