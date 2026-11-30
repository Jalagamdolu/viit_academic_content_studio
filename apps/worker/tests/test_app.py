import pytest
from viit_core.db import UnsafeDatabaseRoleError
from viit_worker.app import build_app


def test_app_registers_namespaced_tasks() -> None:
    app = build_app("postgresql://worker_app:pw@localhost:5432/db")
    # The API's SQL enqueue function defers exactly this task name.
    assert "viit:syllabus_extract" in app.tasks
    assert "viit:retry_stalled_jobs" in app.tasks
    assert "viit:co_po_suggest" in app.tasks
    assert "viit:lesson_plan_generate" in app.tasks


@pytest.mark.parametrize("user", ["postgres", "service_role", "supabase_admin"])
def test_worker_refuses_privileged_roles(user: str) -> None:
    with pytest.raises(UnsafeDatabaseRoleError):
        build_app(f"postgresql://{user}:pw@localhost:5432/db")
