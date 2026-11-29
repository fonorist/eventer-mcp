"""Shared pytest fixtures. pytest loads this file automatically for every test."""

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine
from sqlmodel import Session

from eventer_mcp.db import init_db, make_engine


@pytest.fixture(autouse=True)
def _never_touch_the_real_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """Safety net for EVERY test: if code reads settings from the environment, it gets
    an in-memory database and no token - never the developer's ~/.eventer-mcp file."""
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    monkeypatch.delenv("EVENTER_TOKEN", raising=False)


@pytest.fixture
def anyio_backend() -> str:
    """The MCP SDK is async (built on anyio). Tests marked `@pytest.mark.anyio`
    use this fixture to know which event loop to run on: plain asyncio."""
    return "asyncio"


@pytest.fixture
def engine() -> Engine:
    """A brand-new, empty in-memory database with all tables, for each test."""
    engine = make_engine("sqlite://")
    init_db(engine)
    return engine


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    """A DB session on the fresh test database. Tests call commit()/flush() themselves."""
    with Session(engine) as session:
        yield session
