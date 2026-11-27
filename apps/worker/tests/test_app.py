from viit_worker.app import build_app


def test_app_builds_without_connecting() -> None:
    app = build_app("postgresql://user:pass@localhost:5432/db")
    assert app is not None
