from viit_core.config import Settings


def test_settings_defaults() -> None:
    settings = Settings()
    assert settings.app_env == "local"
    assert not settings.is_production
