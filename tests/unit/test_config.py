import pytest

from eventer_mcp.config import Settings, default_database_url, load_settings


def test_defaults_when_nothing_is_set() -> None:
    # Arrange
    env: dict[str, str] = {}

    # Act
    settings = load_settings(env)

    # Assert - compare the whole object: one assert, and pytest shows a full diff
    assert settings == Settings(
        database_url=default_database_url(), token=None, admin_key=None, database_url_given=False
    )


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
        database_url="postgresql+psycopg://u:p@h/db",
        token="etk_abc",
        admin_key="secret",
        database_url_given=True,
    )


def test_real_environment_is_used_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setenv("EVENTER_TOKEN", "etk_from_env")

    # Act
    settings = load_settings()

    # Assert
    assert settings.token == "etk_from_env"


def test_http_settings_are_read() -> None:
    # Arrange - what a host like Render sets
    env = {
        "HOST": "0.0.0.0",
        "PORT": "10000",
        "EVENTER_ALLOWED_HOSTS": " a.example.com, b.example.com ,",
    }

    # Act
    settings = load_settings(env)

    # Assert
    assert (settings.host, settings.port, settings.allowed_hosts) == (
        "0.0.0.0",
        10000,
        ("a.example.com", "b.example.com"),
    )


def test_http_defaults_only_this_computer_can_connect() -> None:
    # Act
    settings = load_settings({})

    # Assert
    assert (settings.host, settings.port, settings.allowed_hosts) == ("127.0.0.1", 8000, ())


@pytest.mark.parametrize("port", ["abc", "0", "70000", "-1"])
def test_bad_port_is_refused_when_serving_http(port: str) -> None:
    # Act + Assert
    with pytest.raises(ValueError, match="PORT must be a number"):
        load_settings({"PORT": port}, http=True)


def test_bad_port_is_ignored_in_stdio_mode() -> None:
    """stdio never listens on a port: a stray PORT must not stop Claude Desktop's server."""
    # Act
    settings = load_settings({"PORT": "abc"})

    # Assert
    assert settings.port == 8000


@pytest.mark.parametrize(
    ("env", "given"),
    [({"DATABASE_URL": "postgresql://h/db"}, True), ({}, False), ({"DATABASE_URL": " "}, False)],
    ids=["set", "unset", "blank"],
)
def test_settings_know_whether_a_database_was_chosen(env: dict[str, str], given: bool) -> None:
    # Act
    settings = load_settings(env)

    # Assert
    assert settings.database_url_given is given
