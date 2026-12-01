"""Application settings, read once from environment variables.

Every variable is documented in `.env.example` at the repo root. Keep that file
in sync when you add a field here.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal, cast

from pydantic import BaseModel, model_validator

Environment = Literal["local", "test", "staging", "production"]


class LlmTaskConfig(BaseModel):
    model: str  # first model of the chain (recorded as requested_model)
    fallback: str | None = None  # second model of the chain, if any
    chain: list[str]  # every model, in order (see viit_llm: model chain)
    thinking_level: str | None = None


LLM_TASKS = (
    "extraction", "co_po", "lesson_plan", "resources", "question_paper",
    "question_tag", "notes", "quiz",
)  # fmt: skip
NO_DEV_PROVIDER_TASKS = frozenset({"extraction"})  # PDF input: Gemini only


class Settings(BaseModel):
    """Typed view of the environment."""

    app_env: Environment = "local"
    log_level: str = "INFO"

    # API connects as api_app; the worker as worker_app. Never a superuser/service role.
    database_url: str = ""
    worker_database_url: str = ""
    # Sealed lane (Module 2): the worker reads/writes the exam schema ONLY as worker_exam
    worker_exam_database_url: str = ""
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
    storage_bucket_sealed_papers: str = "sealed-papers"  # question papers only
    signed_url_ttl_s: int = 300

    # Uploads
    upload_max_bytes: int = 20 * 1024 * 1024
    upload_max_pages: int = 60

    # Gemini (paid key only in production, rule 7). Model ids per task; see docs/llm.md.
    gemini_api_key: str = ""
    # Per task: primary model, fallback (used when the primary is overloaded), thinking level
    # (minimal | low | medium | high; "" = model default). See docs/llm.md.
    gemini_model_extraction: str = "gemini-3.8-flash"
    gemini_model_extraction_fallback: str = "gemini-3.6-flash"
    gemini_thinking_extraction: str = "minimal"  # evals: 3/3 at minimal (3.8 maps to low)
    gemini_model_co_po: str = "gemini-3.8-flash"
    gemini_model_co_po_fallback: str = "gemini-3.6-flash"
    gemini_thinking_co_po: str = "low"
    gemini_model_lesson_plan: str = "gemini-3.8-flash"
    gemini_model_lesson_plan_fallback: str = "gemini-3.6-flash"
    gemini_thinking_lesson_plan: str = "low"
    # Optional ordered chain per task, comma-separated (GEMINI_CHAIN_<TASK>); when empty
    # the chain is the model and its fallback above. Free quotas are per model, so a longer
    # chain keeps free-tier development going (docs/llm.md).
    gemini_chain_extraction: tuple[str, ...] = ()
    gemini_chain_co_po: tuple[str, ...] = ()
    gemini_chain_lesson_plan: tuple[str, ...] = ()
    # Modules 2-4 (same shape: model, fallback, thinking, optional chain)
    gemini_model_resources: str = "gemini-3.8-flash"
    gemini_model_resources_fallback: str = "gemini-3.6-flash"
    gemini_thinking_resources: str = "minimal"
    gemini_chain_resources: tuple[str, ...] = ()
    gemini_model_question_paper: str = "gemini-3.8-flash"
    gemini_model_question_paper_fallback: str = "gemini-3.6-flash"
    gemini_thinking_question_paper: str = "low"
    gemini_chain_question_paper: tuple[str, ...] = ()
    gemini_model_question_tag: str = "gemini-3.8-flash"
    gemini_model_question_tag_fallback: str = "gemini-3.6-flash"
    gemini_thinking_question_tag: str = "minimal"
    gemini_chain_question_tag: tuple[str, ...] = ()
    gemini_model_notes: str = "gemini-3.8-flash"
    gemini_model_notes_fallback: str = "gemini-3.6-flash"
    gemini_thinking_notes: str = "low"
    gemini_chain_notes: tuple[str, ...] = ()
    gemini_model_quiz: str = "gemini-3.8-flash"
    gemini_model_quiz_fallback: str = "gemini-3.6-flash"
    gemini_thinking_quiz: str = "low"
    gemini_chain_quiz: tuple[str, ...] = ()
    # Module 3 retrieval: Gemini embeddings (pgvector column size must match)
    gemini_embedding_model: str = "gemini-embedding-001"
    gemini_embedding_dim: int = 768
    # Question papers: real (non-synthetic) papers only with a paid-tier key (rule 7)
    gemini_key_tier: str = "free"  # free | paid
    # Groq: dev-only last rung of a chain ("groq:<model>"); docs/llm.md
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    llm_run_token_budget: int = 200_000
    llm_max_concurrency: int = 2  # Gemini requests in flight per process
    llm_timeout_s: float = 120.0

    # Worker
    job_queue: str = "default"  # Procrastinate queue this process uses (tests use their own)
    job_timeout_s: int = 600
    stalled_after_s: int = 660  # > job_timeout_s

    # Module 1 academic settings. TODO(VIIT) #5: attainment method; #24: teaching methods.
    co_po_averaging_method: str = "mean_nonzero"
    lesson_methods: tuple[str, ...] = (
        "Lecture",
        "Lecture with board work",
        "Discussion",
        "Demonstration",
        "Problem solving",
        "Flipped classroom",
        "Quiz",
        "Revision",
    )

    # Documents: Gotenberg (internal network only, basic auth)
    # Module 4: course resource curator (free sources only; docs/resources.md)
    youtube_api_key: str = ""
    openalex_api_key: str = ""
    resources_contact: str = ""  # contact in our User-Agent (Wikipedia/Open Library/arXiv)
    resources_language: str = "en"  # TODO(VIIT) #31: English only for now
    resources_min_per_unit: int = 3  # TODO(VIIT) #32
    resources_max_per_unit: int = 6
    resources_max_video_minutes: int = 60  # TODO(VIIT) #33
    linkcheck_timeout_s: float = 10.0
    linkcheck_max_bytes: int = 1_048_576

    gotenberg_url: str = "http://gotenberg:3000"
    gotenberg_username: str = ""
    gotenberg_password: str = ""
    gotenberg_timeout_s: float = 120.0

    # Delivery to Google Drive, only on release. "local" writes to a folder (dev/tests);
    # "google" uses a service account on a Shared Drive (no domain-wide delegation).
    drive_backend: str = "local"  # local | google
    drive_local_root: str = "var/drive"
    # Folder layout under the root; fields: department, course_code, course_title,
    # academic_year, semester, section. TODO(VIIT) #8: VIIT's folder structure.
    drive_folder_layout: str = (
        "{department}/{course_code} \u2013 {course_title}/{academic_year}/Section {section}"
    )
    google_service_account_file: str = ""  # path to the service account JSON key
    google_drive_shared_drive_id: str = ""
    google_drive_root_folder_id: str = ""  # folder inside the Shared Drive (default: its root)

    # Alerts: email with links only, never document text. Local: Supabase's mail catcher.
    # TODO(VIIT) #11: production email provider.
    smtp_host: str = ""
    smtp_port: int = 25
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = False
    alert_email_from: str = ""
    app_public_url: str = "http://localhost:8080"  # links in alerts point here

    @model_validator(mode="after")
    def _groq_is_dev_only(self) -> Settings:
        for task in LLM_TASKS:
            if not any(m.startswith("groq:") for m in self.llm_task(task).chain):
                continue
            if task in NO_DEV_PROVIDER_TASKS:
                raise ValueError(f"groq: models cannot be used for {task} (PDF input)")
            if self.gemini_key_tier == "paid" or self.app_env == "production":
                raise ValueError("groq: models are dev-only (not with a paid key or in production)")
        return self

    def llm_task(self, task: str) -> LlmTaskConfig:
        """Model chain and thinking level for a task (extraction, co_po, lesson_plan,
        resources, question_paper, question_tag, notes, quiz)."""
        chain = list(getattr(self, f"gemini_chain_{task}")) or [
            m
            for m in (
                getattr(self, f"gemini_model_{task}"),
                getattr(self, f"gemini_model_{task}_fallback"),
            )
            if m
        ]
        chain = list(dict.fromkeys(chain))
        return LlmTaskConfig(
            model=chain[0] if chain else "",
            fallback=chain[1] if len(chain) > 1 else None,
            chain=chain,
            thinking_level=getattr(self, f"gemini_thinking_{task}") or None,
        )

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


def _env_list(name: str) -> tuple[str, ...]:
    return tuple(p.strip() for p in _env(name).split(",") if p.strip())


def load_settings() -> Settings:
    """Read settings from the environment (uncached; tests use this)."""
    return Settings(
        app_env=cast(Environment, _env("APP_ENV", "local")),
        log_level=_env("LOG_LEVEL", "INFO"),
        database_url=_env("DATABASE_URL"),
        worker_database_url=_env("WORKER_DATABASE_URL"),
        worker_exam_database_url=_env("WORKER_EXAM_DATABASE_URL"),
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
        storage_bucket_sealed_papers=_env("STORAGE_BUCKET_SEALED_PAPERS", "sealed-papers"),
        signed_url_ttl_s=int(_env("SIGNED_URL_TTL_S", "300")),
        upload_max_bytes=int(_env("UPLOAD_MAX_BYTES", str(20 * 1024 * 1024))),
        upload_max_pages=int(_env("UPLOAD_MAX_PAGES", "60")),
        gemini_api_key=_env("GEMINI_API_KEY"),
        gemini_model_extraction=_env("GEMINI_MODEL_EXTRACTION", "gemini-3.8-flash"),
        gemini_model_extraction_fallback=_env(
            "GEMINI_MODEL_EXTRACTION_FALLBACK", "gemini-3.6-flash"
        ),
        gemini_thinking_extraction=_env("GEMINI_THINKING_EXTRACTION", "minimal"),
        gemini_model_co_po=_env("GEMINI_MODEL_CO_PO", "gemini-3.8-flash"),
        gemini_model_co_po_fallback=_env("GEMINI_MODEL_CO_PO_FALLBACK", "gemini-3.6-flash"),
        gemini_thinking_co_po=_env("GEMINI_THINKING_CO_PO", "low"),
        gemini_model_lesson_plan=_env("GEMINI_MODEL_LESSON_PLAN", "gemini-3.8-flash"),
        gemini_model_lesson_plan_fallback=_env(
            "GEMINI_MODEL_LESSON_PLAN_FALLBACK", "gemini-3.6-flash"
        ),
        gemini_thinking_lesson_plan=_env("GEMINI_THINKING_LESSON_PLAN", "low"),
        gemini_chain_extraction=_env_list("GEMINI_CHAIN_EXTRACTION"),
        gemini_chain_co_po=_env_list("GEMINI_CHAIN_CO_PO"),
        gemini_chain_lesson_plan=_env_list("GEMINI_CHAIN_LESSON_PLAN"),
        gemini_model_resources=_env("GEMINI_MODEL_RESOURCES", "gemini-3.8-flash"),
        gemini_model_resources_fallback=_env("GEMINI_MODEL_RESOURCES_FALLBACK", "gemini-3.6-flash"),
        gemini_thinking_resources=_env("GEMINI_THINKING_RESOURCES", "minimal"),
        gemini_chain_resources=_env_list("GEMINI_CHAIN_RESOURCES"),
        gemini_model_question_paper=_env("GEMINI_MODEL_QUESTION_PAPER", "gemini-3.8-flash"),
        gemini_model_question_paper_fallback=_env(
            "GEMINI_MODEL_QUESTION_PAPER_FALLBACK", "gemini-3.6-flash"
        ),
        gemini_thinking_question_paper=_env("GEMINI_THINKING_QUESTION_PAPER", "low"),
        gemini_chain_question_paper=_env_list("GEMINI_CHAIN_QUESTION_PAPER"),
        gemini_model_question_tag=_env("GEMINI_MODEL_QUESTION_TAG", "gemini-3.8-flash"),
        gemini_model_question_tag_fallback=_env(
            "GEMINI_MODEL_QUESTION_TAG_FALLBACK", "gemini-3.6-flash"
        ),
        gemini_thinking_question_tag=_env("GEMINI_THINKING_QUESTION_TAG", "minimal"),
        gemini_chain_question_tag=_env_list("GEMINI_CHAIN_QUESTION_TAG"),
        gemini_model_notes=_env("GEMINI_MODEL_NOTES", "gemini-3.8-flash"),
        gemini_model_notes_fallback=_env("GEMINI_MODEL_NOTES_FALLBACK", "gemini-3.6-flash"),
        gemini_thinking_notes=_env("GEMINI_THINKING_NOTES", "low"),
        gemini_chain_notes=_env_list("GEMINI_CHAIN_NOTES"),
        gemini_model_quiz=_env("GEMINI_MODEL_QUIZ", "gemini-3.8-flash"),
        gemini_model_quiz_fallback=_env("GEMINI_MODEL_QUIZ_FALLBACK", "gemini-3.6-flash"),
        gemini_thinking_quiz=_env("GEMINI_THINKING_QUIZ", "low"),
        gemini_chain_quiz=_env_list("GEMINI_CHAIN_QUIZ"),
        gemini_embedding_model=_env("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001"),
        gemini_embedding_dim=int(_env("GEMINI_EMBEDDING_DIM", "768")),
        gemini_key_tier=_env("GEMINI_KEY_TIER", "free"),
        groq_api_key=_env("GROQ_API_KEY"),
        groq_base_url=_env("GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
        job_queue=_env("JOB_QUEUE", "default"),
        co_po_averaging_method=_env("CO_PO_AVERAGING_METHOD", "mean_nonzero"),
        llm_run_token_budget=int(_env("LLM_RUN_TOKEN_BUDGET", "200000")),
        llm_max_concurrency=int(_env("LLM_MAX_CONCURRENCY", "2")),
        llm_timeout_s=float(_env("LLM_TIMEOUT_S", "120")),
        job_timeout_s=int(_env("JOB_TIMEOUT_S", "600")),
        stalled_after_s=int(_env("STALLED_AFTER_S", "660")),
        youtube_api_key=_env("YOUTUBE_API_KEY"),
        openalex_api_key=_env("OPENALEX_API_KEY"),
        resources_contact=_env("RESOURCES_CONTACT"),
        resources_language=_env("RESOURCES_LANGUAGE", "en"),
        resources_min_per_unit=int(_env("RESOURCES_MIN_PER_UNIT", "3")),
        resources_max_per_unit=int(_env("RESOURCES_MAX_PER_UNIT", "6")),
        resources_max_video_minutes=int(_env("RESOURCES_MAX_VIDEO_MINUTES", "60")),
        linkcheck_timeout_s=float(_env("LINKCHECK_TIMEOUT_S", "10")),
        linkcheck_max_bytes=int(_env("LINKCHECK_MAX_BYTES", "1048576")),
        gotenberg_url=_env("GOTENBERG_URL", "http://gotenberg:3000"),
        gotenberg_username=_env("GOTENBERG_USERNAME"),
        gotenberg_password=_env("GOTENBERG_PASSWORD"),
        gotenberg_timeout_s=float(_env("GOTENBERG_TIMEOUT_S", "120")),
        drive_backend=_env("DRIVE_BACKEND", "local"),
        drive_local_root=_env("DRIVE_LOCAL_ROOT", "var/drive"),
        drive_folder_layout=_env(
            "DRIVE_FOLDER_LAYOUT",
            "{department}/{course_code} \u2013 {course_title}/{academic_year}/Section {section}",
        ),
        google_service_account_file=_env("GOOGLE_SERVICE_ACCOUNT_FILE"),
        google_drive_shared_drive_id=_env("GOOGLE_DRIVE_SHARED_DRIVE_ID"),
        google_drive_root_folder_id=_env("GOOGLE_DRIVE_ROOT_FOLDER_ID"),
        smtp_host=_env("SMTP_HOST"),
        smtp_port=int(_env("SMTP_PORT", "25")),
        smtp_username=_env("SMTP_USERNAME"),
        smtp_password=_env("SMTP_PASSWORD"),
        smtp_starttls=_env("SMTP_STARTTLS", "false").lower() in ("1", "true", "yes"),
        alert_email_from=_env("ALERT_EMAIL_FROM"),
        app_public_url=_env("APP_PUBLIC_URL", "http://localhost:8080"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (cached)."""
    return load_settings()
