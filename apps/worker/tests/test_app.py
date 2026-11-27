import pytest
from viit_core.db import UnsafeDatabaseRoleError
from viit_worker.app import build_app


def test_app_builds_without_connecting() -> None:
    app = build_app("postgresql://worker_app:pw@localhost:5432/db")
    assert app is not None


@pytest.mark.parametrize("user", ["postgres", "service_role", "supabase_admin"])
def test_worker_refuses_privileged_roles(user: str) -> None:
    with pytest.raises(UnsafeDatabaseRoleError):
        build_app(f"postgresql://{user}:pw@localhost:5432/db")
