"""Application settings, read once from environment variables.

Every variable is documented in `.env.example` at the repo root. Keep that file
in sync when you add a field here.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal, cast

from pydantic import BaseModel

Environment = Literal["local", "test", "staging", "production"]


class Settings(BaseModel):
    """Typed view of the environment."""

    app_env: Environment = "local"
    log_level: str = "INFO"

    # API connects as api_app; the worker as worker_app. Never a superuser/service role.
    database_url: str = ""
    worker_database_url: str = ""
    db_pool_min_size: int = 1
    db_pool_max_size: int = 10

    supabase_url: str = ""
    supabase_jwks_url: str = ""
    supabase_jwt_issuer: str = ""
    supabase_jwt_audience: str = "authenticated"
    allowed_email_domain: str = ""

    gotenberg_url: str = "http://gotenberg:3000"
    sentry_dsn: str = ""

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def jwks_url(self) -> str:
        """Explicit JWKS URL, or the Supabase Auth default for SUPABASE_URL."""
        if self.supabase_jwks_url:
            return self.supabase_jwks_url
        if self.supabase_url:
            return self.supabase_url.rstrip("/") + "/auth/v1/.well-known/jwks.json"
        return ""


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def load_settings() -> Settings:
    """Read settings from the environment (uncached; tests use this)."""
    return Settings(
        app_env=cast(Environment, _env("APP_ENV", "local")),
        log_level=_env("LOG_LEVEL", "INFO"),
        database_url=_env("DATABASE_URL"),
        worker_database_url=_env("WORKER_DATABASE_URL"),
        db_pool_min_size=int(_env("DB_POOL_MIN_SIZE", "1")),
        db_pool_max_size=int(_env("DB_POOL_MAX_SIZE", "10")),
        supabase_url=_env("SUPABASE_URL"),
        supabase_jwks_url=_env("SUPABASE_JWKS_URL"),
        supabase_jwt_issuer=_env("SUPABASE_JWT_ISSUER"),
        supabase_jwt_audience=_env("SUPABASE_JWT_AUDIENCE", "authenticated"),
        allowed_email_domain=_env("ALLOWED_EMAIL_DOMAIN"),
        gotenberg_url=_env("GOTENBERG_URL", "http://gotenberg:3000"),
        sentry_dsn=_env("SENTRY_DSN"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (cached)."""
    return load_settings()
