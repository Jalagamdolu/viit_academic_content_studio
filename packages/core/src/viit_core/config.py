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

    # Storage: server-side key, used ONLY for Storage (never for the database).
    supabase_storage_key: str = ""
    supabase_public_url: str = ""  # browser-facing Supabase URL for signed links
    storage_bucket_course_files: str = "course-files"
    signed_url_ttl_s: int = 300

    # Uploads
    upload_max_bytes: int = 20 * 1024 * 1024
    upload_max_pages: int = 60

    # Gemini (paid key only in production, rule 7). Model ids per task; see docs/llm.md.
    gemini_api_key: str = ""
    gemini_model_extraction: str = "gemini-3.8-flash"
    llm_run_token_budget: int = 200_000
    llm_timeout_s: float = 120.0

    # Worker
    job_timeout_s: int = 600
    stalled_after_s: int = 660  # > job_timeout_s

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
        supabase_storage_key=_env("SUPABASE_STORAGE_KEY"),
        supabase_public_url=_env("SUPABASE_PUBLIC_URL"),
        storage_bucket_course_files=_env("STORAGE_BUCKET_COURSE_FILES", "course-files"),
        signed_url_ttl_s=int(_env("SIGNED_URL_TTL_S", "300")),
        upload_max_bytes=int(_env("UPLOAD_MAX_BYTES", str(20 * 1024 * 1024))),
        upload_max_pages=int(_env("UPLOAD_MAX_PAGES", "60")),
        gemini_api_key=_env("GEMINI_API_KEY"),
        gemini_model_extraction=_env("GEMINI_MODEL_EXTRACTION", "gemini-3.8-flash"),
        llm_run_token_budget=int(_env("LLM_RUN_TOKEN_BUDGET", "200000")),
        llm_timeout_s=float(_env("LLM_TIMEOUT_S", "120")),
        job_timeout_s=int(_env("JOB_TIMEOUT_S", "600")),
        stalled_after_s=int(_env("STALLED_AFTER_S", "660")),
        gotenberg_url=_env("GOTENBERG_URL", "http://gotenberg:3000"),
        sentry_dsn=_env("SENTRY_DSN"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (cached)."""
    return load_settings()
