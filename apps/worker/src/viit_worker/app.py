"""The Procrastinate app shared by the worker (and, later, the API to defer jobs)."""

from __future__ import annotations

import procrastinate
from viit_core.db import assert_safe_conninfo

# Queue tables live in the `procrastinate` schema (ADR 0003). They are created by
# supabase/migrations only, never at startup. TODO(phase-2): export the schema SQL
# into a migration (see docs/database-migrations.md).
PROCRASTINATE_SEARCH_PATH = "procrastinate"


def build_app(database_url: str) -> procrastinate.App:
    """Build the Procrastinate app. Refuses privileged roles (connect as worker_app)."""
    assert_safe_conninfo(database_url)
    connector = procrastinate.PsycopgConnector(
        conninfo=database_url,
        kwargs={"options": f"-c search_path={PROCRASTINATE_SEARCH_PATH}"},
    )
    return procrastinate.App(
        connector=connector,
        import_paths=["viit_worker.tasks"],
    )
