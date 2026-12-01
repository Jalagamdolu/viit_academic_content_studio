"""Repo-wide pytest setup: DB-backed tests use the separate `viit_test` database.

The test database is rebuilt from supabase/migrations + seed.sql once per pytest session
(supabase/scripts/test_db.py), so tests never write to the dev database and every run starts
from the same rows. Set VIIT_SKIP_TEST_DB_REBUILD=1 to reuse the current test database.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

TEST_DB = os.environ.setdefault("VIIT_TEST_DB_NAME", "viit_test")
os.environ.setdefault(
    "TEST_DATABASE_URL", f"postgresql://api_app:api-app-local-only@127.0.0.1:54322/{TEST_DB}"
)
os.environ.setdefault(
    "TEST_WORKER_DATABASE_URL",
    f"postgresql://worker_app:worker-app-local-only@127.0.0.1:54322/{TEST_DB}",
)
os.environ.setdefault(
    "TEST_WORKER_EXAM_DATABASE_URL",
    f"postgresql://worker_exam:worker-exam-local-only@127.0.0.1:54322/{TEST_DB}",
)


def _load_test_db_module() -> object:
    path = Path(__file__).resolve().parent / "supabase" / "scripts" / "test_db.py"
    spec = importlib.util.spec_from_file_location("viit_test_db", path)
    if spec is None or spec.loader is None:
        raise FileNotFoundError(path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pytest_sessionstart(session: pytest.Session) -> None:
    if os.environ.get("VIIT_SKIP_TEST_DB_REBUILD") == "1":
        return
    try:
        _load_test_db_module().rebuild(quiet=True)  # type: ignore[attr-defined]
    except (SystemExit, FileNotFoundError, subprocess.CalledProcessError) as exc:
        if os.environ.get("REQUIRE_DB") == "1":
            raise pytest.UsageError(f"could not build the test database: {exc}") from exc
        # No local Supabase: DB-backed tests skip themselves.
