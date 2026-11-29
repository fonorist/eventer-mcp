from pathlib import Path

import pytest
from sqlalchemy import inspect

from eventer_mcp import runtime
from eventer_mcp.config import load_settings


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
