import pytest

from eventer_mcp.config import Settings, default_database_url, load_settings


def test_defaults_when_nothing_is_set() -> None:
    # Arrange
    env: dict[str, str] = {}

    # Act
    settings = load_settings(env)

    # Assert - compare the whole object: one assert, and pytest shows a full diff
    assert settings == Settings(database_url=default_database_url(), token=None, admin_key=None)


def test_default_database_is_sqlite_in_home_folder() -> None:
    # Act
    url = default_database_url()

    # Assert
    assert url.startswith("sqlite:///")
    assert url.endswith(".eventer-mcp/eventer.db")


def test_empty_values_count_as_unset() -> None:
    # Arrange: .env.example lists every variable with an empty value
    env = {"DATABASE_URL": "", "EVENTER_TOKEN": "  ", "EVENTER_ADMIN_KEY": ""}

    # Act
    settings = load_settings(env)

    # Assert
    assert settings == load_settings({})


def test_values_are_read() -> None:
    # Arrange
    env = {
        "DATABASE_URL": "postgresql+psycopg://u:p@h/db",
        "EVENTER_TOKEN": "etk_abc",
        "EVENTER_ADMIN_KEY": "secret",
    }

    # Act
    settings = load_settings(env)

    # Assert
    assert settings == Settings(
        database_url="postgresql+psycopg://u:p@h/db", token="etk_abc", admin_key="secret"
    )


def test_real_environment_is_used_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setenv("EVENTER_TOKEN", "etk_from_env")

    # Act
    settings = load_settings()

    # Assert
    assert settings.token == "etk_from_env"
