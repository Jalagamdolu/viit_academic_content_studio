"""ASGI entry point.

Run locally (any OS; the selector loop is required by psycopg's async driver on Windows):
    uv run uvicorn viit_api.main:app --reload --port 8000 --loop asyncio:SelectorEventLoop
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Request, Response, status
from fastapi.responses import JSONResponse
from psycopg import errors as pg_errors
from psycopg_pool import AsyncConnectionPool
from viit_core.config import Settings, get_settings
from viit_core.db import create_pool
from viit_core.logging import bind_correlation_id, configure_logging, get_logger
from viit_core.storage import Storage, SupabaseStorage

from viit_api.auth import TokenVerifier
from viit_api.routers import (
    courses,
    departments,
    health,
    jobs,
    materials,
    me,
    module1,
    offerings,
    outputs,
    question_papers,
    resources,
    syllabus,
    templates,
)

log = get_logger("viit_api")

_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

# SQLSTATE -> (HTTP status, safe message). Database messages may contain data, so they
# are never returned or logged.
_DB_ERRORS: dict[type[psycopg.Error], tuple[int, str]] = {
    pg_errors.InsufficientPrivilege: (status.HTTP_403_FORBIDDEN, "Not allowed"),
    pg_errors.UniqueViolation: (status.HTTP_409_CONFLICT, "Already exists"),
    pg_errors.ForeignKeyViolation: (status.HTTP_409_CONFLICT, "Related record missing or in use"),
    pg_errors.CheckViolation: (status.HTTP_422_UNPROCESSABLE_CONTENT, "Invalid value"),
    pg_errors.NotNullViolation: (status.HTTP_422_UNPROCESSABLE_CONTENT, "Missing value"),
    pg_errors.SerializationFailure: (status.HTTP_409_CONFLICT, "Changed by someone else; reload"),
}


def build_pool(settings: Settings) -> AsyncConnectionPool | None:
    if not settings.database_url:
        return None
    return create_pool(
        settings.database_url,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
    )


def build_storage(settings: Settings) -> Storage | None:
    if not (settings.supabase_url and settings.supabase_storage_key):
        return None
    return SupabaseStorage(
        settings.supabase_url,
        settings.supabase_storage_key,
        public_url=settings.supabase_public_url,
    )


def build_verifier(settings: Settings) -> TokenVerifier | None:
    if not settings.jwks_url:
        return None
    return TokenVerifier(
        jwks_url=settings.jwks_url,
        issuer=settings.supabase_jwt_issuer,
        audience=settings.supabase_jwt_audience,
    )


def create_app(
    settings: Settings | None = None,
    *,
    verifier: TokenVerifier | None = None,
    pool: AsyncConnectionPool | None = None,
    storage: Storage | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json=settings.app_env != "local")
    if settings.is_production and not settings.allowed_email_domain:
        raise RuntimeError("ALLOWED_EMAIL_DOMAIN must be set in production")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        own_pool = app.state.pool is None
        if own_pool:
            app.state.pool = build_pool(settings)
        if app.state.pool is not None:
            await app.state.pool.open(wait=False)
        try:
            yield
        finally:
            if own_pool and app.state.pool is not None:
                await app.state.pool.close()
                app.state.pool = None

    app = FastAPI(
        title="VIIT Academic Content & Course File Studio API",
        version="0.2.0",
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.verifier = verifier if verifier is not None else build_verifier(settings)
    app.state.pool = pool
    app.state.storage = storage if storage is not None else build_storage(settings)

    @app.middleware("http")
    async def correlation_and_access_log(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get("x-request-id", "")
        correlation_id = incoming if _REQUEST_ID.match(incoming) else uuid.uuid4().hex
        bind_correlation_id(correlation_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            log.exception("request.failed", method=request.method, path=request.url.path)
            raise
        response.headers["X-Request-ID"] = correlation_id
        log.info(
            "request.completed",
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        return response

    for exc_type, (code, message) in _DB_ERRORS.items():

        def _handler(
            request: Request, exc: Exception, code: int = code, message: str = message
        ) -> JSONResponse:
            log.warning("db.error", sqlstate=getattr(exc, "sqlstate", None), status=code)
            return JSONResponse(status_code=code, content={"detail": message})

        app.add_exception_handler(exc_type, _handler)

    app.include_router(health.router)
    app.include_router(me.router)
    app.include_router(departments.router)
    app.include_router(courses.router)
    app.include_router(offerings.router)
    app.include_router(syllabus.router)
    app.include_router(jobs.router)
    app.include_router(module1.router)
    app.include_router(outputs.router)
    app.include_router(resources.router)
    app.include_router(question_papers.router)
    app.include_router(materials.router)
    app.include_router(templates.router)
    return app


app = create_app()
