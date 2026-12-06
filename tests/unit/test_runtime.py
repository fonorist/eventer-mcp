import logging
from pathlib import Path

import pytest
from sqlalchemy import inspect

from eventer_mcp import runtime
from eventer_mcp.config import Settings, load_settings


@pytest.fixture(autouse=True)
def _reset() -> None:
    runtime.set_runtime(None)


def test_build_runtime_creates_the_tables(tmp_path: Path) -> None:
    # Arrange
    settings = load_settings({"DATABASE_URL": f"sqlite:///{(tmp_path / 'r.db').as_posix()}"})

    # Act
    built = runtime.build_runtime("stdio", settings)

    # Assert
    tables = set(inspect(built.engine).get_table_names())
    assert {"user", "event", "invite", "membership", "removedguest"} <= tables


def test_runtime_is_built_once_on_first_use() -> None:
    # Act - the environment points at an in-memory DB (tests/conftest.py safety net)
    first = runtime.get_runtime()
    second = runtime.get_runtime()

    # Assert
    assert (first is second, first.transport, first.settings.database_url) == (
        True,
        "stdio",
        "sqlite://",
    )


@pytest.mark.parametrize(
    ("transport", "token", "warned"),
    [("stdio", None, True), ("stdio", "etk_something", False), ("http", None, False)],
)
def test_running_without_a_token_says_so(
    caplog: pytest.LogCaptureFixture, transport: str, token: str | None, warned: bool
) -> None:
    """A client that drops EVENTER_TOKEN (e.g. the MCP Inspector) must not fail silently."""
    # Arrange
    settings = Settings(database_url="sqlite://", token=token, admin_key=None)

    # Act
    with caplog.at_level(logging.WARNING, logger="eventer_mcp.runtime"):
        runtime.build_runtime(transport, settings)  # type: ignore[arg-type]

    # Assert
    assert ("acting as the local user 'Me'" in caplog.text) is warned


@pytest.mark.parametrize(
    ("url", "logged"),
    [
        (  # hosted Postgres: the password must not reach stderr / Claude Desktop's logs
            "postgresql+psycopg://eventer:s3cret@db.example.com/eventer",
            "postgresql+psycopg://eventer:***@db.example.com/eventer",
        ),
        ("sqlite:///C:/Users/george/eventer.db", "sqlite:///C:/Users/george/eventer.db"),
    ],
)
def test_logged_database_url_hides_the_password(url: str, logged: str) -> None:
    # Act
    shown = runtime.safe_url(url)

    # Assert
    assert shown == logged
