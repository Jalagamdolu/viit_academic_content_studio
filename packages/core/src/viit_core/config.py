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
    database_url: str = ""
    supabase_url: str = ""
    allowed_email_domain: str = ""
    gotenberg_url: str = "http://gotenberg:3000"
    sentry_dsn: str = ""

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (cached)."""
    return Settings(
        app_env=cast(Environment, _env("APP_ENV", "local")),
        log_level=_env("LOG_LEVEL", "INFO"),
        database_url=_env("DATABASE_URL"),
        supabase_url=_env("SUPABASE_URL"),
        allowed_email_domain=_env("ALLOWED_EMAIL_DOMAIN"),
        gotenberg_url=_env("GOTENBERG_URL", "http://gotenberg:3000"),
        sentry_dsn=_env("SENTRY_DSN"),
    )
