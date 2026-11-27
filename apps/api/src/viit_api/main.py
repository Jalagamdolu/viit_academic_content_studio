"""ASGI entry point: `uvicorn viit_api.main:app`."""

from __future__ import annotations

from fastapi import FastAPI
from viit_core.config import get_settings
from viit_core.logging import configure_logging

from viit_api.routers import health


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.app_env != "local")
    app = FastAPI(
        title="VIIT Academic Content & Course File Studio API",
        version="0.1.0",
        # Interactive docs only outside production.
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )
    app.include_router(health.router)
    # TODO(phase-2): include feature routers once they have authorised endpoints.
    return app


app = create_app()
